"""Glue between libpurple (via Pgi) and the Matrix session of one account.

Everything here runs on the GLib main thread; network work happens on the
asyncio thread through the Bridge.
"""
import asyncio
import concurrent.futures
import errno
import re
import secrets
import traceback
from pathlib import Path

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

from . import log
from .bridge import Bridge
from .conversation import RoomManager
from .matrix_backend.actions import RoomActions, SendError
from .matrix_backend.errors import ErrorKind, MatrixError
from .matrix_backend.events import Event, RoomState
from .matrix_backend.media import MediaFiles
from .matrix_backend.session import AccountConfig, Credentials, MatrixSession
from .matrix_backend.sync import StateStore, SyncLoop
from .matrix_backend.verification import VerificationManager
from .render.outbound import convert_outgoing
from .verification_ui import EVENTS as VERIFICATION_EVENTS
from .verification_ui import VerificationUI

_ROOM_REF = re.compile(r"^(![^\s]+|#[^:\s]+:\S+)$")  # a room ID (!id, or !id:server) or alias (#name:server)
_USER_ID = re.compile(r"^@[^:\s]+:\S+$")

HISTORY_LINES = 30
PROGRESS_STEPS = 4
TYPING_REFRESH_SECONDS = 30  # matches the typing notice timeout sent to the homeserver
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


def pickle_key(account: Pgi.Account) -> str:
    """The passphrase protecting the encryption keys on disk; created on first use."""
    key = account.get_string("matrix_pickle_key", None)
    if not key:
        key = secrets.token_urlsafe(32)
        account.set_string("matrix_pickle_key", key)
    return key


def account_dir(account: Pgi.Account) -> Path:
    return Path(Pgi.user_dir()) / "matrix" / re.sub(r"[^A-Za-z0-9._@-]", "_", account.get_username())


def read_config(account: Pgi.Account) -> AccountConfig:
    return AccountConfig(
        username=account.get_username(),
        password=account.get_password() or None,
        homeserver_url=account.get_string("homeserver", "") or "",
        device_name=account.get_string("device_name", "") or "Pidgin (pymatrix)",
        store_dir=account_dir(account) / "keys",
        pickle_key=pickle_key(account),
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
        self._actions: RoomActions | None = None
        self._verification: VerificationManager | None = None
        self._verification_ui: VerificationUI | None = None
        self._rooms: RoomManager | None = None
        self._show_reactions = True
        self._history_lines = 0
        # People we started a conversation with that sync has not reported yet: lower-case ID -> the
        # messages waiting for the room, or its id once it exists.
        self._new_directs: dict[str, list[str] | str] = {}
        # Computed here: Pgi calls belong on the main thread.
        self._store_dir = account_dir(account)

    # -- main thread ------------------------------------------------------
    def start(self) -> None:
        config = read_config(self._account)
        self._session = MatrixSession(
            config, load_credentials(self._account), self._progress_from_loop, self._open_url_from_loop)
        self._show_reactions = self._account.get_bool("show_reactions", True)
        self._history_lines = max(0, self._account.get_int("history_lines", HISTORY_LINES))
        connection = self._account.get_connection()
        self._rooms = RoomManager(connection, self._request_members, self._synced, self._request_history)
        self._verification_ui = VerificationUI(connection, self._verification_answered)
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

    # -- what the user does (called by libpurple on the main thread) -------------------
    def join_chat(self, ref: str) -> None:
        """Open a room we are in, accept an invitation, or join by ID or alias."""
        if self._rooms.join_chat(ref):
            return
        if self._actions is None:
            self._rooms.join_failed(ref, "The connection is not ready yet.")
        elif not _ROOM_REF.match(ref):
            self._rooms.join_failed(ref, "%s is neither a room you are in nor a room ID (!id...) or alias (#name:server)." % ref)
        else:
            invite = self._rooms.invite(ref)
            self._join(ref, invite.inviter_id if invite is not None and invite.is_direct else None)

    def _join(self, ref: str, direct_with: str | None) -> None:
        async def join() -> str:
            room_id = await self._actions.join_room(ref)
            if direct_with is not None:
                await self._actions.mark_direct(direct_with, room_id)
            return room_id

        def done(f: concurrent.futures.Future) -> None:  # asyncio thread
            try:
                room_id = f.result()
            except concurrent.futures.CancelledError:
                return
            except SendError as exc:
                self._deliver(self._rooms.join_failed, ref, exc.message)
                return
            except Exception:
                log.error("joining %s failed:\n%s" % (ref, traceback.format_exc()))
                self._deliver(self._rooms.join_failed, ref, "Unexpected internal error; see the debug log.")
                return
            self._deliver(self._rooms.joined, room_id)

        self._bridge.run(join()).add_done_callback(done)

    def reject_chat(self, room_id: str) -> None:
        """The user declined an invitation."""
        if self._actions is not None and self._rooms.take_invite(room_id) is not None:
            self._tell_failure(self._actions.leave_room(room_id), "Decline invitation", "Could not decline the invitation")

    def node_action(self, action: str, is_chat: bool, name: str) -> None:
        """A buddy list menu entry; there is only "leave"."""
        room_id = name if is_chat else self._rooms.im_room(name)
        if action != "leave" or room_id is None or self._actions is None:
            return
        title = self._rooms.title(room_id)
        self._account.get_connection().request_choice(
            "Leave", "Leave \u201c%s\u201d?" % title,
            "You stop receiving its messages and need a new invitation to come back to a private room.",
            "Leave", "Cancel", self._leave_answered, (room_id, title),
        )

    def _leave_answered(self, choice: int, data) -> None:
        room_id, title = data
        if choice == 0 and self._actions is not None:
            self._tell_failure(self._actions.leave_room(room_id), "Leave", "Could not leave \u201c%s\u201d" % title)

    def _tell_failure(self, coro, title: str, primary: str) -> None:
        """Run an action whose only visible result is a message when it fails."""

        def done(f: concurrent.futures.Future) -> None:  # asyncio thread
            try:
                f.result()
                return
            except concurrent.futures.CancelledError:
                return
            except SendError as exc:
                reason = exc.message
            except Exception:
                log.error("%s failed:\n%s" % (title, traceback.format_exc()))
                reason = "Unexpected internal error; see the debug log."
            self._deliver(lambda: self._account.get_connection().notify_error(title, primary, reason))

        self._bridge.run(coro).add_done_callback(done)

    def send_im(self, who: str, message: str) -> int:
        if self._actions is None:
            return -errno.ENOTCONN
        key = who.lower()
        room_id = self._rooms.im_room(who)
        if room_id is not None:
            self._new_directs.pop(key, None)
        else:
            room_id = self._new_directs.get(key)
        if isinstance(room_id, list):  # the conversation is being created: the message waits for it
            room_id.append(message)
        elif room_id is None:
            if _USER_ID.match(who):
                self._start_direct(who, message)
            else:
                self._rooms.send_failed(
                    None, message, "%s is not a Matrix ID (@name:server); there is no conversation with that name." % who,
                    who=who)
        else:
            self._rooms.announce_im_encryption(room_id)
            self._send(room_id, message)
        return 1  # libpurple shows the message; failures follow as an error line

    def _start_direct(self, who: str, message: str) -> None:
        """First message to somebody we have no direct room with: create it, then send."""
        key = who.lower()
        self._new_directs[key] = [message]

        def done(f: concurrent.futures.Future) -> None:  # asyncio thread
            try:
                room_id = f.result()
                reason = None
            except concurrent.futures.CancelledError:
                return
            except SendError as exc:
                room_id, reason = None, exc.message
            except Exception:
                log.error("starting a conversation failed:\n" + traceback.format_exc())
                room_id, reason = None, "Unexpected internal error; see the debug log."
            self._deliver(self._direct_started, who, room_id, reason)

        self._bridge.run(self._actions.start_direct(who)).add_done_callback(done)

    def _direct_started(self, who: str, room_id: str | None, reason: str | None) -> None:
        waiting = self._new_directs.get(who.lower())
        if not isinstance(waiting, list):
            return
        if room_id is None:
            del self._new_directs[who.lower()]
            for message in waiting:
                self._rooms.send_failed(None, message, "the conversation could not be started: %s" % reason, who=who)
            return
        self._new_directs[who.lower()] = room_id
        self._rooms.announce_new_direct(who)
        for message in waiting:
            self._send(room_id, message)

    def chat_send(self, chat_id: int, message: str) -> int:
        room_id = self._rooms.chat_room(chat_id)
        if self._actions is None or room_id is None:
            return -errno.ENOTCONN
        self._rooms.echo_chat(chat_id, message)
        self._send(room_id, message)
        return 0

    def send_typing(self, who: str, state: Pgi.TypingState) -> int:
        room_id = self._rooms.im_room(who) if self._actions is not None else None
        if room_id is None:
            return 0
        typing = state == Pgi.TypingState.TYPING
        self._bridge.run(self._actions.set_typing(room_id, typing))
        return TYPING_REFRESH_SECONDS if typing else 0

    def set_topic(self, chat_id: int, topic: str) -> None:
        room_id = self._rooms.chat_room(chat_id)
        if self._actions is None or room_id is None:
            return
        self._submit(self._actions.set_topic(room_id, topic), room_id, "Topic: " + topic)

    def conversation_created(self, is_chat: bool, name: str) -> None:
        if not is_chat:
            self._rooms.im_opened(name)

    def conversation_deleted(self, is_chat: bool, name: str) -> None:
        if not is_chat:
            self._rooms.im_closed(name)

    def _request_history(self, room_id: str) -> bool:
        """Start loading the history of a room that just opened. ``True``: ``show_history`` will be called."""
        if self._sync is None or self._history_lines <= 0:
            return False
        future = self._bridge.run(self._sync.history(room_id, self._history_lines))

        def done(f: concurrent.futures.Future) -> None:  # asyncio thread
            try:
                lines = f.result()
            except concurrent.futures.CancelledError:
                return
            except Exception as exc:
                log.warning("loading the history of %s failed: %r" % (room_id, exc))
                lines = []
            self._deliver(self._rooms.show_history, room_id, lines)  # also when empty: it releases waiting lines

        future.add_done_callback(done)
        return True

    def conversation_seen(self, is_chat: bool, name: str) -> None:
        """The user looked at a conversation: tell the room (read receipt)."""
        if self._actions is None:
            return
        room_id = self._rooms.conversation_room(is_chat, name)
        event_id = self._rooms.take_receipt(room_id) if room_id else None
        if event_id:
            self._bridge.run(self._actions.send_receipt(room_id, event_id))

    # -- session verification ------------------------------------------------------------
    def activate_action(self, name: str) -> None:
        if name == "verify":
            if self._verification is None:
                self._account.get_connection().notify_error(
                    "Matrix", "Cannot verify this session", "This account has no encryption key store.")
            else:
                self._run_verification(self._verification.request())

    def _verification_answered(self, tx_id: str, what: str) -> None:
        if self._verification is None:
            return
        coro = {
            "accept": lambda: self._verification.accept(tx_id),
            "decline": lambda: self._verification.decline(tx_id),
            "match": lambda: self._verification.confirm(tx_id, True),
            "mismatch": lambda: self._verification.confirm(tx_id, False),
        }[what]()
        self._run_verification(coro)

    def _run_verification(self, coro) -> None:
        future = self._bridge.run(coro)

        def done(f: concurrent.futures.Future) -> None:
            try:
                f.result()
            except concurrent.futures.CancelledError:
                pass
            except Exception:
                log.error("verification step failed:\n" + traceback.format_exc())

        future.add_done_callback(done)

    def _send(self, room_id: str, message: str) -> None:
        outgoing = convert_outgoing(message)
        if outgoing.body:
            self._submit(self._actions.send_message(room_id, outgoing), room_id, message)

    def _submit(self, coro, room_id: str, shown: str) -> None:
        """Run an action on the asyncio thread; a failure becomes an error line in the conversation."""
        future = self._bridge.run(coro)

        def done(f: concurrent.futures.Future) -> None:  # asyncio thread
            try:
                f.result()
                return
            except concurrent.futures.CancelledError:
                return
            except SendError as exc:
                reason = exc.message
            except Exception:
                log.error("action failed:\n" + traceback.format_exc())
                reason = "Unexpected internal error; see the debug log."
            self._deliver(self._rooms.send_failed, room_id, shown, reason)

        future.add_done_callback(done)

    def chat_left(self, chat_id: int) -> None:
        self._rooms.chat_left(chat_id)

    def _open_url_from_loop(self, url: str) -> None:
        self._deliver(self._show_sign_in_page, url)

    def _show_sign_in_page(self, url: str) -> None:
        """Single sign-on: the browser opens the homeserver's page; a dialog keeps the address for when it did not."""
        connection = self._account.get_connection()
        connection.open_uri(url)
        connection.request_choice(
            "Matrix sign-in", "Sign in with your browser",
            "Pidgin has opened the sign-in page of your homeserver. If nothing opened, paste this address "
            "into a browser:\n\n%s" % url,
            "Open it again", "Cancel", self._sign_in_answered, url,
        )

    def _sign_in_answered(self, choice: int, url: str) -> None:
        if choice == 0:
            self._show_sign_in_page(url)
        else:
            if self._future is not None:
                self._future.cancel()
            self._fail(ErrorKind.AUTHENTICATION_FAILED, "The sign-in was cancelled.")

    def _credentials_ready(self, credentials: Credentials) -> None:
        self._account.get_connection().close_requests()  # the sign-in dialog, if there was one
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

    async def _fetch_display_name(self, user_id: str) -> None:
        """How libpurple labels our own messages; not worth failing the connection over."""
        try:
            resp = await self._session.client.get_displayname(user_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("could not fetch the display name of %s" % user_id)
            return
        name = getattr(resp, "displayname", None)
        if name:
            self._deliver(lambda: self._account.get_connection().set_display_name(name))

    async def _deliver_batch(self, batch: list[Event]) -> None:
        """Hand a batch to the main thread and wait until it was shown (the sync token is saved after)."""
        loop = asyncio.get_running_loop()
        done = loop.create_future()

        def on_main() -> None:
            try:
                if not self._closed:
                    for event in batch:
                        if isinstance(event, VERIFICATION_EVENTS):
                            self._verification_ui.handle(event)
                    self._rooms.handle([e for e in batch if not isinstance(e, VERIFICATION_EVENTS)])
            finally:
                loop.call_soon_threadsafe(done.set_result, None)

        self._bridge.to_main(on_main)
        await done

    async def _run(self) -> None:
        assert self._session is not None
        try:
            credentials = await self._session.connect()
            self._deliver(self._credentials_ready, credentials)
            await self._fetch_display_name(credentials.user_id)
            store = StateStore(self._store_dir)
            client = self._session.client
            media = MediaFiles(self._store_dir / "media", client)
            if client.olm is not None:
                self._verification = VerificationManager(client, self._deliver_batch)
            self._sync = SyncLoop(
                client, credentials.user_id, credentials.device_id, store,
                self._deliver_batch, self._show_reactions, self._verification, media,
            )
            self._actions = RoomActions(self._session.client)
            await self._sync.run()
        except MatrixError as exc:
            self._deliver(self._fail, exc.kind, exc.message)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.error("unexpected error while connecting:\n" + traceback.format_exc())
            self._deliver(self._fail, ErrorKind.OTHER, "Unexpected internal error; see the debug log.")
