"""The Pgi.Protocol implementation libpurple calls into (main thread)."""
import errno

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

from . import log
from .bridge import Bridge
from .connection import AccountConnection


PROTOCOL_ID = "prpl-pymatrix"  # must match host/pymatrix.c


class MatrixProtocol(Pgi.Protocol):
    def __init__(self, bridge: Bridge) -> None:
        super().__init__()
        self._bridge = bridge
        self._connections: dict[str, AccountConnection] = {}
        self.connect("conversation-updated", self._on_conversation_updated)
        self.connect("conversation-created", self._on_conversation_created)
        self.connect("conversation-deleted", self._on_conversation_deleted)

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

    def do_send_im(self, connection: Pgi.Connection, who: str, message: str, flags) -> int:
        active = self._active(connection)
        if active is None:
            return -errno.ENOTCONN
        try:
            return active.send_im(who, message)
        except Exception as exc:
            log.error("send_im failed: %r" % exc)
            return -errno.EIO

    def do_chat_send(self, connection: Pgi.Connection, chat_id: int, message: str, flags) -> int:
        active = self._active(connection)
        if active is None:
            return -errno.ENOTCONN
        try:
            return active.chat_send(chat_id, message)
        except Exception as exc:
            log.error("chat_send failed: %r" % exc)
            return -errno.EIO

    def do_send_typing(self, connection: Pgi.Connection, who: str, state: Pgi.TypingState) -> int:
        active = self._active(connection)
        try:
            return active.send_typing(who, state) if active is not None else 0
        except Exception as exc:
            log.error("send_typing failed: %r" % exc)
            return 0

    def do_set_chat_topic(self, connection: Pgi.Connection, chat_id: int, topic: str) -> None:
        active = self._active(connection)
        if active is not None:
            active.set_topic(chat_id, topic)

    def _on_conversation_updated(
        self, _self, connection: Pgi.Connection, is_chat: bool, name: str, unseen_count: int
    ) -> None:
        if connection.get_account().get_protocol_id() != PROTOCOL_ID:
            return
        log.misc("conversation-updated name=%s chat=%s unseen=%d" % (name, is_chat, unseen_count))
        active = self._active(connection)
        if active is not None and unseen_count == 0:
            active.conversation_seen(is_chat, name)

    def _on_conversation_created(self, _self, connection: Pgi.Connection, is_chat: bool, name: str) -> None:
        if connection.get_account().get_protocol_id() != PROTOCOL_ID:
            return
        active = self._active(connection)
        if active is not None:
            active.conversation_created(is_chat, name)

    def _on_conversation_deleted(self, _self, connection: Pgi.Connection, is_chat: bool, name: str) -> None:
        if connection.get_account().get_protocol_id() != PROTOCOL_ID:
            return
        active = self._active(connection)
        if active is not None:
            active.conversation_deleted(is_chat, name)

    def do_reject_chat(self, connection: Pgi.Connection, room: str) -> None:
        active = self._active(connection)
        if active is not None:
            active.reject_chat(room)

    def do_node_action(self, connection: Pgi.Connection, action: str, is_chat: bool, name: str) -> None:
        active = self._active(connection)
        if active is not None:
            active.node_action(action, is_chat, name)

    def do_activate_action(self, connection: Pgi.Connection, name: str) -> None:
        active = self._active(connection)
        if active is not None:
            active.activate_action(name)
