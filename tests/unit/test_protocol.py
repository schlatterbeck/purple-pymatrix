"""protocol.py: what libpurple calls, forwarded to the active AccountConnection."""
import errno

import pytest
from gi.repository import GLib, Pgi

from purple_matrix import protocol as protocol_mod
from purple_matrix.protocol import PROTOCOL_ID, MatrixProtocol

from fakes import FakeAccount, FakeBridge, FakeConnection


class FakeAccountConnection:
    instances = []
    start_error = None

    def __init__(self, bridge, account):
        self.bridge = bridge
        self.account = account
        self.calls = []
        FakeAccountConnection.instances.append(self)

    def start(self):
        if FakeAccountConnection.start_error is not None:
            raise FakeAccountConnection.start_error
        self.calls.append(("start",))

    def stop(self):
        self.calls.append(("stop",))

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*args):
            self.calls.append((name, args))

        return call


@pytest.fixture
def proto(monkeypatch):
    FakeAccountConnection.instances = []
    FakeAccountConnection.start_error = None
    monkeypatch.setattr(protocol_mod, "AccountConnection", FakeAccountConnection)
    return MatrixProtocol(FakeBridge())


def connect(proto, account=None):
    account = account or FakeAccount()
    active = FakeAccountConnection(FakeBridge(), account)
    proto._connections[account.get_username()] = active
    return FakeConnection(account), active


def test_all_conversation_signals_are_connected(proto):
    assert set(proto.handlers) == {"conversation-updated", "conversation-created", "conversation-deleted"}


def test_login_starts_and_registers_the_connection(proto):
    account = FakeAccount()
    proto.do_login(account)
    (active,) = FakeAccountConnection.instances
    assert proto._connections[account.get_username()] is active
    assert active.calls == [("start",)]


def test_login_stops_the_previous_connection(proto):
    account = FakeAccount()
    stale = FakeAccountConnection(FakeBridge(), account)
    proto._connections[account.get_username()] = stale
    proto.do_login(account)
    assert stale.calls == [("stop",)]


def test_login_failure_is_reported_on_the_connection(proto):
    FakeAccountConnection.start_error = RuntimeError("boom")
    account = FakeAccount()
    proto.do_login(account)
    (active,) = FakeAccountConnection.instances
    assert active.calls == []  # start() raised before it got going
    assert account.connection.called("report_error") == [
        (Pgi.ConnectionError.OTHER, "Internal error: boom")
    ]


def test_close_stops_and_forgets_the_connection(proto):
    connection, active = connect(proto)
    proto.do_close(connection)
    assert active.calls == [("stop",)]
    assert proto._connections == {}


def test_send_im_without_a_connection_is_enotconn(proto):
    connection, _ = connect(proto)
    proto._connections.clear()
    assert proto.do_send_im(connection, "bob", "hi", 0) == -errno.ENOTCONN


def test_send_im_forwards_and_returns_the_result(proto):
    connection, active = connect(proto)

    def send(who, message):
        active.calls.append(("send_im", (who, message)))
        return 1

    active.send_im = send
    assert proto.do_send_im(connection, "bob", "hi", 0) == 1
    assert active.calls == [("send_im", ("bob", "hi"))]


def test_send_im_failure_returns_eio(proto):
    connection, active = connect(proto)

    def send(who, message):
        raise RuntimeError("boom")

    active.send_im = send
    assert proto.do_send_im(connection, "bob", "hi", 0) == -errno.EIO
    assert any(call[1] == Pgi.DebugLevel.ERROR for call in Pgi.calls)


def test_chat_send_without_a_connection_is_enotconn(proto):
    connection, _ = connect(proto)
    proto._connections.clear()
    assert proto.do_chat_send(connection, 1, "hi", 0) == -errno.ENOTCONN


def test_chat_send_failure_returns_eio(proto):
    connection, active = connect(proto)

    def send(chat_id, message):
        raise RuntimeError("boom")

    active.chat_send = send
    assert proto.do_chat_send(connection, 1, "hi", 0) == -errno.EIO


def test_send_typing_is_zero_without_a_connection(proto):
    connection, _ = connect(proto)
    proto._connections.clear()
    assert proto.do_send_typing(connection, "bob", Pgi.TypingState.TYPING) == 0


def test_send_typing_swallows_errors(proto):
    connection, active = connect(proto)

    def send(who, state):
        raise RuntimeError("boom")

    active.send_typing = send
    assert proto.do_send_typing(connection, "bob", Pgi.TypingState.TYPING) == 0


@pytest.mark.parametrize("method, forwarded, args", [
    ("do_join_chat", "join_chat", ("!room:hs",)),
    ("do_chat_leave", "chat_left", (1,)),
    ("do_set_chat_topic", "set_topic", (1, "topic")),
    ("do_reject_chat", "reject_chat", ("!room:hs",)),
    ("do_node_action", "node_action", ("leave", True, "!room:hs")),
    ("do_activate_action", "activate_action", ("verify",)),
])
def test_calls_are_forwarded_to_the_active_connection(proto, method, forwarded, args):
    connection, active = connect(proto)
    getattr(proto, method)(connection, *args)
    assert active.calls == [(forwarded, args)]


def test_conversation_updated_marks_seen_only_without_unseen(proto):
    connection, active = connect(proto)
    proto._on_conversation_updated(None, connection, False, "bob", 0)
    assert active.calls == [("conversation_seen", (False, "bob"))]
    active.calls.clear()
    proto._on_conversation_updated(None, connection, False, "bob", 3)
    assert active.calls == []


def test_conversation_signals_ignore_other_protocols(proto):
    account = FakeAccount(protocol_id="prpl-other")
    connection = FakeConnection(account)
    active = FakeAccountConnection(FakeBridge(), account)
    proto._connections[account.get_username()] = active
    proto._on_conversation_updated(None, connection, True, "room", 0)
    proto._on_conversation_created(None, connection, True, "room")
    proto._on_conversation_deleted(None, connection, True, "room")
    assert active.calls == []


def test_conversation_created_and_deleted_are_forwarded(proto):
    connection, active = connect(proto)
    proto._on_conversation_created(None, connection, True, "room")
    proto._on_conversation_deleted(None, connection, False, "bob")
    assert active.calls == [
        ("conversation_created", (True, "room")),
        ("conversation_deleted", (False, "bob")),
    ]


def test_protocol_id_matches_the_host_plugin():
    assert PROTOCOL_ID == "prpl-pymatrix"


def test_login_failure_survives_a_closed_connection(proto):
    FakeAccountConnection.start_error = RuntimeError("boom")
    account = FakeAccount()
    account.connection.fail_on["report_error"] = GLib.Error("the connection is gone")
    proto.do_login(account)  # must not raise
    assert any(call[1] == Pgi.DebugLevel.ERROR for call in Pgi.calls)
