"""The Pgi.Protocol implementation libpurple calls into (main thread)."""
import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

from . import log
from .bridge import Bridge
from .connection import AccountConnection


class MatrixProtocol(Pgi.Protocol):
    def __init__(self, bridge: Bridge) -> None:
        super().__init__()
        self._bridge = bridge
        self._connections: dict[str, AccountConnection] = {}

    def do_login(self, account: Pgi.Account) -> None:
        username = account.get_username()
        stale = self._connections.pop(username, None)
        if stale is not None:
            stale.stop()
        try:
            connection = AccountConnection(self._bridge, account)
            self._connections[username] = connection
            connection.start()
        except Exception as exc:
            log.error("login of %s failed: %r" % (username, exc))
            try:
                account.get_connection().report_error(Pgi.ConnectionError.OTHER, "Internal error: %s" % exc)
            except GLib.Error:
                pass

    def do_close(self, connection: Pgi.Connection) -> None:
        username = connection.get_account().get_username()
        active = self._connections.pop(username, None)
        if active is not None:
            active.stop()

    def _active(self, connection: Pgi.Connection) -> AccountConnection | None:
        return self._connections.get(connection.get_account().get_username())

    def do_join_chat(self, connection: Pgi.Connection, room: str) -> None:
        active = self._active(connection)
        if active is not None:
            active.join_chat(room)

    def do_chat_leave(self, connection: Pgi.Connection, chat_id: int) -> None:
        active = self._active(connection)
        if active is not None:
            active.chat_left(chat_id)
