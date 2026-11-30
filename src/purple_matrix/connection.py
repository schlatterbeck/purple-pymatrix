"""Glue between libpurple (via Pgi) and the Matrix session of one account.

Everything here runs on the GLib main thread; network work happens on the
asyncio thread through the Bridge.
"""
import asyncio
import concurrent.futures
import re
import traceback
from pathlib import Path

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

from . import log
from .bridge import Bridge
from .conversation import RoomManager
from .matrix_backend.errors import ErrorKind, MatrixError
from .matrix_backend.events import Event, RoomState
from .matrix_backend.session import AccountConfig, Credentials, MatrixSession
from .matrix_backend.sync import StateStore, SyncLoop

PROGRESS_STEPS = 4
CLOSE_TIMEOUT = 5.0

_PGI_ERROR = {
    ErrorKind.NETWORK: Pgi.ConnectionError.NETWORK,
    ErrorKind.INVALID_USERNAME: Pgi.ConnectionError.INVALID_USERNAME,
    ErrorKind.AUTHENTICATION_FAILED: Pgi.ConnectionError.AUTHENTICATION_FAILED,
    ErrorKind.AUTHENTICATION_IMPOSSIBLE: Pgi.ConnectionError.AUTHENTICATION_IMPOSSIBLE,
    ErrorKind.ENCRYPTION: Pgi.ConnectionError.ENCRYPTION,
    ErrorKind.INVALID_SETTINGS: Pgi.ConnectionError.INVALID_SETTINGS,
    ErrorKind.OTHER: Pgi.ConnectionError.OTHER,
}

# Account settings that hold the saved session. They are not shown in the
# account dialog; libpurple persists them in accounts.xml next to the password.
_STORED_KEYS = ("user_id", "device_id", "access_token", "homeserver", "session_key")


def read_config(account: Pgi.Account) -> AccountConfig:
    return AccountConfig(
        username=account.get_username(),
        password=account.get_password() or None,
        homeserver_url=account.get_string("homeserver", "") or "",
        device_name=account.get_string("device_name", "") or "Pidgin (purple-matrix)",
    )


def load_credentials(account: Pgi.Account) -> Credentials | None:
    values = {key: account.get_string("matrix_" + key, None) for key in _STORED_KEYS}
    if not all(values.values()):
        return None
    return Credentials(**values)


def save_credentials(account: Pgi.Account, credentials: Credentials) -> None:
    for key in _STORED_KEYS:
        account.set_string("matrix_" + key, getattr(credentials, key))


class AccountConnection:
    def __init__(self, bridge: Bridge, account: Pgi.Account) -> None:
        self._bridge = bridge
        self._account = account
        self._username = account.get_username()
        self._closed = False
        self._step = 0
        self._future: concurrent.futures.Future | None = None
        self._session: MatrixSession | None = None
        self._sync: SyncLoop | None = None
        self._rooms: RoomManager | None = None
        self._show_reactions = True
        # Computed here: Pgi calls belong on the main thread.
        self._store_dir = Path(Pgi.user_dir()) / "matrix" / re.sub(r"[^A-Za-z0-9._@-]", "_", self._username)

    # -- main thread ------------------------------------------------------
    def start(self) -> None:
        config = read_config(self._account)
        self._session = MatrixSession(config, load_credentials(self._account), self._progress_from_loop)
        self._show_reactions = self._account.get_bool("show_reactions", True)
        connection = self._account.get_connection()
        self._rooms = RoomManager(connection, self._request_members, self._synced)
        connection.set_state(Pgi.ConnectionState.CONNECTING)
        self._update_progress("Connecting")
        self._future = self._bridge.run(self._run())

    def stop(self) -> None:
        """Called from libpurple's close(): stop everything before returning."""
        self._closed = True
        if self._future is not None:
            self._future.cancel()
        if self._session is None:
            return
        try:
            self._bridge.run(self._session.close()).result(CLOSE_TIMEOUT)
        except concurrent.futures.TimeoutError:
            log.warning("closing the session of %s timed out" % self._username)
        except Exception as exc:
            log.warning("closing the session of %s failed: %r" % (self._username, exc))

    def _deliver(self, fn, *args) -> None:
        """Run ``fn(*args)`` on the main thread unless the connection was closed meanwhile."""

        def call() -> None:
            if self._closed:
                return
            try:
                fn(*args)
            except GLib.Error as exc:
                log.warning("dropped update for %s: %s" % (self._username, exc.message))

        self._bridge.to_main(call)

    def _update_progress(self, text: str) -> None:
        step = min(self._step, PROGRESS_STEPS - 1)
        self._step += 1
        self._account.get_connection().update_progress(text, step, PROGRESS_STEPS)

    def join_chat(self, room: str) -> None:
        self._rooms.join_chat(room)

    def chat_left(self, chat_id: int) -> None:
        self._rooms.chat_left(chat_id)

    def _credentials_ready(self, credentials: Credentials) -> None:
        save_credentials(self._account, credentials)
        self._update_progress("Loading rooms")
        log.info("%s logged in as %s (device %s)" % (self._username, credentials.user_id, credentials.device_id))

    def _synced(self) -> None:
        self._account.get_connection().set_state(Pgi.ConnectionState.CONNECTED)
        log.info("%s connected" % self._username)

    def _request_members(self, room_id: str) -> None:
        if self._sync is None:
            return
        future = self._bridge.run(self._sync.fetch_members(room_id))

        def done(f: concurrent.futures.Future) -> None:  # runs on the asyncio thread
            try:
                state = f.result()
            except Exception as exc:
                log.warning("loading the members of %s failed: %r" % (room_id, exc))
                return
            if state is not None:
                self._deliver(self._rooms.apply_members, state)

        future.add_done_callback(done)

    def _fail(self, kind: ErrorKind, message: str) -> None:
        log.warning("%s: connection failed (%s): %s" % (self._username, kind.value, message))
        self._account.get_connection().report_error(_PGI_ERROR[kind], message)

    # -- asyncio thread ---------------------------------------------------
    def _progress_from_loop(self, text: str) -> None:
        self._deliver(self._update_progress, text)

    async def _deliver_batch(self, batch: list[Event]) -> None:
        """Hand a batch to the main thread and wait until it was shown (the sync token is saved after)."""
        loop = asyncio.get_running_loop()
        done = loop.create_future()

        def on_main() -> None:
            try:
                if not self._closed:
                    self._rooms.handle(batch)
            finally:
                loop.call_soon_threadsafe(done.set_result, None)

        self._bridge.to_main(on_main)
        await done

    async def _run(self) -> None:
        assert self._session is not None
        try:
            credentials = await self._session.connect()
            self._deliver(self._credentials_ready, credentials)
            store = StateStore(self._store_dir)
            self._sync = SyncLoop(
                self._session.client, credentials.user_id, credentials.device_id, store,
                self._deliver_batch, self._show_reactions,
            )
            await self._sync.run()
        except MatrixError as exc:
            self._deliver(self._fail, exc.kind, exc.message)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.error("unexpected error while connecting:\n" + traceback.format_exc())
            self._deliver(self._fail, ErrorKind.OTHER, "Unexpected internal error; see the debug log.")
