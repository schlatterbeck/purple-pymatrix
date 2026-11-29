"""M0 spike: an echo protocol that exercises every libpurple <-> Python path.

Replaced by the real Matrix implementation from M1 onwards.
"""
import concurrent.futures
import itertools
import time

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

from . import log
from .bridge import Bridge


class MatrixProtocol(Pgi.Protocol):
    def __init__(self, bridge: Bridge) -> None:
        super().__init__()
        self._bridge = bridge
        self._pending: dict[str, set[concurrent.futures.Future]] = {}
        self._chat_ids = itertools.count(1)

    # -- helpers ---------------------------------------------------------
    def _track(self, username: str, future: concurrent.futures.Future) -> None:
        pending = self._pending.setdefault(username, set())
        pending.add(future)
        future.add_done_callback(pending.discard)

    @staticmethod
    def _username(connection: Pgi.Connection) -> str:
        return connection.get_account().get_username()

    def _deliver(self, connection: Pgi.Connection, action) -> None:
        """Run ``action(connection)`` on the main thread, tolerating a closed connection."""
        username = self._username(connection)

        def call() -> None:
            if username not in self._pending:
                return  # closed in the meantime
            try:
                action(connection)
            except GLib.Error as exc:
                log.warning("dropped delivery for %s: %s" % (username, exc.message))

        self._bridge.to_main(call)

    # -- Pgi.Protocol vfuncs --------------------------------------------
    def do_login(self, account: Pgi.Account) -> None:
        username = account.get_username()
        log.info("login %s homeserver=%s" % (username, account.get_string("homeserver", "")))
        self._pending[username] = set()
        connection = account.get_connection()
        connection.set_state(Pgi.ConnectionState.CONNECTING)

        async def connect() -> None:
            import asyncio

            await asyncio.sleep(0.05)
            self._deliver(connection, lambda c: c.set_state(Pgi.ConnectionState.CONNECTED))

        self._track(username, self._bridge.run(connect()))

    def do_close(self, connection: Pgi.Connection) -> None:
        username = self._username(connection)
        log.info("close %s" % username)
        for future in self._pending.pop(username, ()):
            future.cancel()

    def do_send_im(self, connection, who, message, flags) -> int:
        async def echo() -> None:
            import asyncio

            await asyncio.sleep(0.02)
            self._deliver(
                connection,
                lambda c: c.got_im(who, "echo: " + message, Pgi.MessageFlags.RECV, int(time.time())),
            )

        self._track(self._username(connection), self._bridge.run(echo()))
        return 1

    def do_join_chat(self, connection, room) -> None:
        chat_id = next(self._chat_ids)

        async def join() -> None:
            import asyncio

            await asyncio.sleep(0.02)
            self._deliver(connection, lambda c: c.got_joined_chat(chat_id, room))

        self._track(self._username(connection), self._bridge.run(join()))

    def do_chat_leave(self, connection, chat_id) -> None:
        log.info("leave chat %d" % chat_id)

    def do_chat_send(self, connection, chat_id, message, flags) -> int:
        async def echo() -> None:
            import asyncio

            await asyncio.sleep(0.02)
            self._deliver(
                connection,
                lambda c: c.got_chat_in(
                    chat_id, "echo-bot", "echo: " + message, Pgi.MessageFlags.RECV, int(time.time())
                ),
            )

        self._track(self._username(connection), self._bridge.run(echo()))
        return 0
