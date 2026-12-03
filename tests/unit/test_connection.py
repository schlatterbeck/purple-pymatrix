"""connection.py: one account's session, from libpurple's calls to the backend and back."""
import asyncio
import concurrent.futures
import errno
import types
from pathlib import Path

import pytest
from gi.repository import GLib, Pgi

from purple_matrix import connection as connection_mod
from purple_matrix.connection import (
    AccountConnection,
    account_dir,
    load_credentials,
    pickle_key,
    read_config,
    save_credentials,
)
from purple_matrix.conversation import RoomManager
from purple_matrix.matrix_backend.actions import SendError
from purple_matrix.matrix_backend.errors import ErrorKind, MatrixError
from purple_matrix.matrix_backend.events import Invite, VerificationStatus
from purple_matrix.matrix_backend.session import Credentials

from fakes import (
    FakeAccount,
    FakeActions,
    FakeBridge,
    FakeFuture,
    FakeSync,
    FakeVerification,
    line,
    room_state,
)


def test_pickle_key_is_created_once():
    account = FakeAccount()
    key = pickle_key(account)
    assert key
    assert account.strings["matrix_pickle_key"] == key
    assert pickle_key(account) == key


def test_account_dir_uses_the_user_directory(monkeypatch):
    monkeypatch.setattr(Pgi, "user_dir_path", "/tmp/purple")
    assert account_dir(FakeAccount(username="@alice:example.org")) == Path(
        "/tmp/purple/matrix/@alice_example.org"
    )


def test_read_config_fills_in_the_defaults():
    account = FakeAccount(username="@alice:example.org", password="")
    config = read_config(account)
    assert config.username == "@alice:example.org"
    assert config.password is None
    assert config.homeserver_url == ""
    assert config.device_name == "Pidgin (pymatrix)"
    assert config.store_dir == Path("/tmp/purple-test/matrix/@alice_example.org/keys")
    assert config.pickle_key == account.strings["matrix_pickle_key"]


def test_read_config_keeps_the_account_settings():
    account = FakeAccount(strings={"homeserver": "https://hs", "device_name": "Laptop"})
    config = read_config(account)
    assert config.homeserver_url == "https://hs"
    assert config.device_name == "Laptop"


def test_credentials_need_all_stored_values():
    assert load_credentials(FakeAccount()) is None
    strings = {f"matrix_{key}": "x" for key in ("user_id", "device_id", "access_token", "homeserver")}
    assert load_credentials(FakeAccount(strings=strings)) is None  # session_key missing
    strings["matrix_session_key"] = "k"
    assert load_credentials(FakeAccount(strings=strings)) == Credentials(
        user_id="x", device_id="x", access_token="x", homeserver="x", session_key="k"
    )


def test_save_credentials_stores_every_field():
    account = FakeAccount()
    save_credentials(account, Credentials("@a:hs", "DEV", "T", "https://hs", "k"))
    assert account.strings == {
        "matrix_user_id": "@a:hs",
        "matrix_device_id": "DEV",
        "matrix_access_token": "T",
        "matrix_homeserver": "https://hs",
        "matrix_session_key": "k",
    }


@pytest.fixture
def make():
    def build(account=None, bridge=None):
        account = account or FakeAccount()
        bridge = bridge or FakeBridge()
        return AccountConnection(bridge, account), bridge, account

    return build


def bare(make, **kwargs):
    """A connection without ``start()``: the room manager is real, the session is not."""
    conn, bridge, account = make(bridge=FakeBridge(execute=True), **kwargs)
    conn._rooms = RoomManager(account.connection, lambda room_id: None, lambda: None, lambda room_id: False)
    return conn, bridge, account


def test_start_connects_and_reports_progress(make):
    conn, bridge, account = make()
    conn.start()
    assert account.connection.called("set_state") == [(Pgi.ConnectionState.CONNECTING,)]
    assert account.connection.called("update_progress") == [
        ("Connecting", 0, connection_mod.PROGRESS_STEPS)
    ]
    assert len(bridge.coros) == 1
    assert conn._session is not None


def test_progress_steps_stop_at_the_last_one(make):
    conn, bridge, account = make()
    conn.start()
    for text in ("rooms", "history", "done", "more"):
        conn._update_progress(text)
    steps = [args[1] for args in account.connection.called("update_progress")]
    assert steps == [0, 1, 2, 3, 3]


def test_send_im_needs_a_ready_connection(make):
    conn, bridge, account = make()
    conn.start()
    assert conn.send_im("@bob:hs", "hi") == -errno.ENOTCONN
    assert len(bridge.coros) == 1


def test_send_im_uses_the_existing_direct_room(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    conn._actions = FakeActions()
    assert conn.send_im("@bob:hs", "hi") == 1
    (room_id, outgoing) = conn._actions.called("send_message")[0]
    assert room_id == "!dm:hs"
    assert outgoing.body == "hi"


def test_send_im_starts_a_direct_conversation(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    assert conn.send_im("@bob:hs", "hi") == 1
    assert conn._actions.called("start_direct") == [("@bob:hs",)]
    assert conn._new_directs["@bob:hs"] == ["hi"]


def test_send_im_to_a_plain_name_reports_a_failure(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    assert conn.send_im("bob", "hi") == 1
    (peer, text, flags, _ts) = account.connection.called("im_write_system")[0]
    assert peer == "bob"
    assert "is not a Matrix ID" in text
    assert flags == Pgi.MessageFlags.ERROR


def test_direct_started_sends_the_waiting_messages(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    conn._new_directs["@bob:hs"] = ["hi", "there"]
    conn._direct_started("@bob:hs", "!dm:hs", None)
    assert conn._new_directs["@bob:hs"] == "!dm:hs"
    assert [args[0] for args in conn._actions.called("send_message")] == ["!dm:hs", "!dm:hs"]
    assert account.connection.called("im_write_system")[0][1].startswith("@bob:hs has been invited")


def test_direct_started_reports_why_it_failed(make):
    conn, bridge, account = make()
    conn.start()
    conn._new_directs["@bob:hs"] = ["hi"]
    conn._direct_started("@bob:hs", None, "no such user")
    assert "@bob:hs" not in conn._new_directs
    (_peer, text, _flags, _ts) = account.connection.called("im_write_system")[0]
    assert text == "Not delivered \u201chi\u201d: the conversation could not be started: no such user"


def test_chat_send_echoes_and_sends(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state(own_label="Alice")])
    conn._rooms.join_chat("!room:hs")
    conn._actions = FakeActions()
    assert conn.chat_send(1, "hi") == 0
    (chat_id, who, html, _flags, _ts) = account.connection.called("got_chat_in")[0]
    assert (chat_id, who, html) == (1, "Alice", "hi")
    assert conn._actions.called("send_message")[0][0] == "!room:hs"


def test_chat_send_without_an_open_room_fails(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    assert conn.chat_send(9, "hi") == -errno.ENOTCONN


def test_typing_goes_to_the_direct_room(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    conn._actions = FakeActions()
    assert conn.send_typing("@bob:hs", Pgi.TypingState.TYPING) == connection_mod.TYPING_REFRESH_SECONDS
    assert conn._actions.called("set_typing") == [("!dm:hs", True)]
    assert conn.send_typing("@bob:hs", Pgi.TypingState.NOT_TYPING) == 0
    assert conn._actions.called("set_typing")[-1] == ("!dm:hs", False)


def test_typing_without_a_room_is_a_no_op(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    assert conn.send_typing("@bob:hs", Pgi.TypingState.TYPING) == 0
    assert conn._actions.calls == []


def test_topic_failure_is_reported_in_the_chat(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state()])
    conn._rooms.join_chat("!room:hs")
    conn._actions = FakeActions()
    conn.set_topic(1, "hello")
    assert conn._actions.called("set_topic") == [("!room:hs", "hello")]
    bridge.futures[-1].set_exception(RuntimeError("boom"))
    (chat_id, text, _flags, _ts) = account.connection.called("chat_write_system")[0]
    assert chat_id == 1
    assert text.startswith("Not delivered \u201cTopic: hello\u201d")


def test_join_without_a_session_reports_why(make):
    conn, bridge, account = make()
    conn.start()
    conn.join_chat("!new:hs")
    assert account.connection.called("notify_error") == [
        ("Join room", "Cannot open !new:hs", "The connection is not ready yet.")
    ]
    assert account.connection.called("got_join_chat_failed") == [("!new:hs",)]


def test_join_rejects_names_that_are_not_room_references(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    conn.join_chat("bob")
    (_title, _primary, reason) = account.connection.called("notify_error")[0]
    assert "neither a room you are in" in reason


def test_join_by_room_id(make):
    conn, bridge, account = bare(make)
    conn._actions = FakeActions()
    conn._actions.results["join_room"] = "!new:hs"
    conn.join_chat("!new:hs")
    assert conn._actions.called("join_room") == [("!new:hs",)]
    assert conn._rooms._open_when_known == {"!new:hs"}


def test_join_failure_is_reported(make):
    conn, bridge, account = bare(make)
    conn._actions = FakeActions()
    conn._actions.fail["join_room"] = SendError("no such room")
    conn.join_chat("!new:hs")
    assert account.connection.called("got_join_chat_failed") == [("!new:hs",)]
    assert account.connection.called("notify_error")[0][2] == "no such room"


def test_accepting_a_direct_invite_marks_the_room_direct(make):
    conn, bridge, account = bare(make)
    conn._actions = FakeActions()
    conn._actions.results["join_room"] = "!dm:hs"
    conn._rooms.handle([Invite("!dm:hs", "@bob:hs", "Bob", None, True)])
    conn.join_chat("!dm:hs")
    assert conn._actions.called("mark_direct") == [("@bob:hs", "!dm:hs")]


def test_declining_an_invitation_leaves_the_room(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    conn._rooms.handle([Invite("!dm:hs", "@bob:hs", "Bob", None, True)])
    conn.reject_chat("!dm:hs")
    assert conn._actions.called("leave_room") == [("!dm:hs",)]
    assert conn._rooms.invite("!dm:hs") is None


def test_leaving_a_room_asks_first(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state(name="Lounge")])
    conn._rooms.join_chat("!room:hs")
    conn._actions = FakeActions()
    conn.node_action("leave", True, "!room:hs")
    (title, primary, _secondary, first, second, callback, data) = account.connection.called(
        "request_choice"
    )[0]
    assert title == "Leave"
    assert primary == "Leave \u201cLounge\u201d?"
    assert (first, second) == ("Leave", "Cancel")
    callback(0, data)
    assert conn._actions.called("leave_room") == [("!room:hs",)]


def test_other_node_actions_do_nothing(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    conn.node_action("leave", False, "@bob:hs")  # no IM with that person
    conn.node_action("info", True, "!room:hs")
    assert account.connection.called("request_choice") == []


def test_reading_a_conversation_sends_one_receipt(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    conn._actions = FakeActions()
    conn._rooms.handle([line(room_id="!dm:hs", event_id="e9")])
    conn.conversation_seen(False, "@bob:hs")
    conn.conversation_seen(False, "@bob:hs")
    assert conn._actions.called("send_receipt") == [("!dm:hs", "e9")]


def test_verify_without_encryption_reports_why(make):
    conn, bridge, account = make()
    conn.start()
    conn.activate_action("verify")
    assert account.connection.called("notify_error") == [
        ("Matrix", "Cannot verify this session", "This account has no encryption key store.")
    ]


def test_verify_requests_a_verification(make):
    conn, bridge, account = make()
    conn.start()
    conn._verification = FakeVerification()
    conn.activate_action("verify")
    assert conn._verification.called("request") == [()]


@pytest.mark.parametrize("what, expected", [
    ("accept", ("accept", ("tx",))),
    ("decline", ("decline", ("tx",))),
    ("match", ("confirm", ("tx", True))),
    ("mismatch", ("confirm", ("tx", False))),
])
def test_verification_answers_are_forwarded(make, what, expected):
    conn, bridge, account = make()
    conn.start()
    conn._verification = FakeVerification()
    conn._verification_answered("tx", what)
    assert conn._verification.calls == [expected]


@pytest.mark.parametrize("kind, code", [
    (ErrorKind.NETWORK, Pgi.ConnectionError.NETWORK),
    (ErrorKind.INVALID_USERNAME, Pgi.ConnectionError.INVALID_USERNAME),
    (ErrorKind.AUTHENTICATION_FAILED, Pgi.ConnectionError.AUTHENTICATION_FAILED),
    (ErrorKind.AUTHENTICATION_IMPOSSIBLE, Pgi.ConnectionError.AUTHENTICATION_IMPOSSIBLE),
    (ErrorKind.ENCRYPTION, Pgi.ConnectionError.ENCRYPTION),
    (ErrorKind.INVALID_SETTINGS, Pgi.ConnectionError.INVALID_SETTINGS),
    (ErrorKind.OTHER, Pgi.ConnectionError.OTHER),
])
def test_failures_map_onto_purple_error_codes(make, kind, code):
    conn, bridge, account = make()
    conn._fail(kind, "boom")
    assert account.connection.called("report_error") == [(code, "boom")]


def test_deliver_drops_updates_after_close(make):
    conn, bridge, account = make()
    seen = []
    conn._closed = True
    conn._deliver(seen.append, 1)
    assert seen == []


def test_deliver_swallows_glib_errors(make):
    conn, bridge, account = make()

    def explode():
        raise GLib.Error("window gone")

    conn._deliver(explode)
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)


def test_stop_cancels_the_run_and_closes_the_session(make):
    conn, bridge, account = make()
    conn.start()
    future = conn._future
    conn.stop()
    assert future.cancelled
    assert conn._closed
    assert len(bridge.coros) == 2  # _run and the session close


def test_credentials_are_saved_and_the_dialog_closed(make):
    conn, bridge, account = make()
    conn.start()
    conn._credentials_ready(Credentials("@a:hs", "DEV", "T", "https://hs", "k"))
    assert account.connection.called("close_requests") == [()]
    assert account.strings["matrix_device_id"] == "DEV"
    assert account.connection.called("update_progress")[-1][0] == "Loading rooms"


def test_synced_marks_the_connection_connected(make):
    conn, bridge, account = make()
    conn._synced()
    assert account.connection.called("set_state") == [(Pgi.ConnectionState.CONNECTED,)]


def test_cancelling_the_browser_sign_in_fails_the_connection(make):
    conn, bridge, account = make()
    conn._future = FakeFuture()
    conn._sign_in_answered(1, "https://hs")
    assert conn._future.cancelled
    assert account.connection.called("report_error") == [
        (Pgi.ConnectionError.AUTHENTICATION_FAILED, "The sign-in was cancelled.")
    ]


def test_opening_the_sign_in_page_again(make):
    conn, bridge, account = make()
    conn._sign_in_answered(0, "https://hs")
    assert account.connection.called("open_uri") == [("https://hs",)]
    (title, primary, _secondary, first, _second, _callback, data) = account.connection.called(
        "request_choice"
    )[0]
    assert (title, primary, first, data) == (
        "Matrix sign-in", "Sign in with your browser", "Open it again", "https://hs"
    )


def test_history_is_not_requested_without_a_sync_or_lines(make):
    conn, bridge, account = make()
    conn._history_lines = 30
    assert conn._request_history("!room:hs") is False
    conn._sync = FakeSync()
    conn._history_lines = 0
    assert conn._request_history("!room:hs") is False
    assert bridge.coros == []


def test_history_is_requested_and_shown(make, monkeypatch):
    conn, bridge, account = make()
    conn.start()
    conn._sync = FakeSync()
    conn._history_lines = 10
    shown = []
    monkeypatch.setattr(conn._rooms, "show_history", lambda room_id, lines: shown.append((room_id, lines)))
    assert conn._request_history("!room:hs") is True
    assert conn._sync.called("history") == [("!room:hs", 10)]
    lines = [line(event_id="e1")]
    bridge.futures[-1].set_result(lines)
    assert shown == [("!room:hs", lines)]


def test_members_are_fetched_and_applied(make, monkeypatch):
    conn, bridge, account = make()
    conn.start()
    conn._sync = None
    conn._request_members("!room:hs")
    assert len(bridge.coros) == 1
    conn._sync = FakeSync()
    applied = []
    monkeypatch.setattr(conn._rooms, "apply_members", applied.append)
    conn._request_members("!room:hs")
    state = room_state()
    bridge.futures[-1].set_result(state)
    assert applied == [state]


def test_connect_errors_are_reported(make):
    conn, bridge, account = make()

    class Session:
        client = None

        async def connect(self):
            raise MatrixError(ErrorKind.AUTHENTICATION_FAILED, "bad credentials")

        async def close(self):
            pass

    conn._session = Session()
    asyncio.run(conn._run())
    assert account.connection.called("report_error") == [
        (Pgi.ConnectionError.AUTHENTICATION_FAILED, "bad credentials")
    ]


def test_display_name_is_taken_from_the_server(make):
    conn, bridge, account = make()

    class Client:
        async def get_displayname(self, user_id):
            return types.SimpleNamespace(displayname="Alice")

    conn._session = types.SimpleNamespace(client=Client())
    asyncio.run(conn._fetch_display_name("@alice:hs"))
    assert account.connection.called("set_display_name") == [("Alice",)]


def test_display_name_failure_does_not_fail_the_connection(make):
    conn, bridge, account = make()

    class Client:
        async def get_displayname(self, user_id):
            raise RuntimeError("no")

    conn._session = types.SimpleNamespace(client=Client())
    asyncio.run(conn._fetch_display_name("@alice:hs"))
    assert account.connection.called("set_display_name") == []
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)


def test_deliver_batch_splits_verification_events(make):
    conn, bridge, account = make()
    verification = []
    rooms = []
    conn._verification_ui = types.SimpleNamespace(handle=verification.append)
    conn._rooms = types.SimpleNamespace(handle=rooms.append)
    status = VerificationStatus("tx", "step")
    message = line()
    asyncio.run(conn._deliver_batch([status, message]))
    assert verification == [status]
    assert rooms == [[message]]


def test_send_im_waits_for_a_conversation_being_created(make):
    conn, bridge, account = make()
    conn.start()
    conn._actions = FakeActions()
    conn._new_directs["@bob:hs"] = []
    assert conn.send_im("@bob:hs", "hi") == 1
    assert conn._new_directs["@bob:hs"] == ["hi"]
    assert conn._actions.calls == []


def test_start_direct_reports_a_failure(make):
    conn, bridge, account = bare(make)
    conn._actions = FakeActions()
    conn._actions.fail["start_direct"] = SendError("cannot create the room")
    conn.send_im("@bob:hs", "hi")
    assert conn._actions.called("start_direct") == [("@bob:hs",)]
    (_peer, text, _flags, _ts) = account.connection.called("im_write_system")[0]
    assert text == (
        "Not delivered \u201chi\u201d: the conversation could not be started: cannot create the room"
    )
    assert "@bob:hs" not in conn._new_directs


def test_direct_started_ignores_a_conversation_that_is_no_longer_waiting(make):
    conn, bridge, account = bare(make)
    conn._direct_started("@bob:hs", "!dm:hs", None)
    assert conn._new_directs == {}


def test_conversation_opened_asks_for_history_and_closed_resets_it(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    conn._sync = FakeSync()
    conn._history_lines = 5
    conn.conversation_created(True, "!room:hs")  # chats load their history when the window opens
    conn.conversation_created(False, "@bob:hs")
    conn.conversation_deleted(False, "@bob:hs")
    conn.conversation_created(False, "@bob:hs")
    assert conn._sync.called("history") == [("!dm:hs", 5), ("!dm:hs", 5)]


def test_history_failure_is_delivered_as_no_lines(make, monkeypatch):
    conn, bridge, account = make()
    conn.start()
    conn._sync = FakeSync()
    conn._history_lines = 5
    shown = []
    monkeypatch.setattr(conn._rooms, "show_history", lambda room_id, lines: shown.append((room_id, lines)))
    conn._request_history("!room:hs")
    bridge.futures[-1].set_exception(RuntimeError("boom"))
    assert shown == [("!room:hs", [])]


def test_member_list_failure_is_logged(make, monkeypatch):
    conn, bridge, account = make()
    conn.start()
    conn._sync = FakeSync()
    applied = []
    monkeypatch.setattr(conn._rooms, "apply_members", applied.append)
    conn._request_members("!room:hs")
    bridge.futures[-1].set_exception(RuntimeError("boom"))
    assert applied == []
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)


def test_send_failure_carries_the_send_error_message(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state()])
    conn._rooms.join_chat("!room:hs")
    conn._actions = FakeActions()
    conn.chat_send(1, "hi")
    bridge.futures[-1].set_exception(SendError("rate limited"))
    (_chat_id, text, _flags, _ts) = account.connection.called("chat_write_system")[0]
    assert text == "Not delivered \u201chi\u201d: rate limited"


def test_cancelled_send_is_silent(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state()])
    conn._rooms.join_chat("!room:hs")
    conn._actions = FakeActions()
    conn.chat_send(1, "hi")
    bridge.futures[-1].set_exception(concurrent.futures.CancelledError())
    assert account.connection.called("chat_write_system") == []


def test_verification_answer_without_a_manager_is_ignored(make):
    conn, bridge, account = make()
    conn.start()
    conn._verification_answered("tx", "accept")
    assert len(bridge.coros) == 1


def test_verification_step_failure_is_logged(make):
    conn, bridge, account = make()
    conn.start()
    conn._verification = FakeVerification()
    conn._verification_answered("tx", "accept")
    bridge.futures[-1].set_exception(RuntimeError("boom"))
    assert any(call[1] == Pgi.DebugLevel.ERROR for call in Pgi.calls)


def test_progress_and_url_are_delivered_on_the_main_thread(make):
    conn, bridge, account = make()
    conn.start()
    conn._progress_from_loop("Connecting")
    conn._open_url_from_loop("https://hs")
    assert account.connection.called("update_progress")[-1][0] == "Connecting"
    assert account.connection.called("open_uri") == [("https://hs",)]


def test_chat_left_is_forwarded(make):
    conn, bridge, account = make()
    conn.start()
    conn._rooms.handle([room_state()])
    conn._rooms.join_chat("!room:hs")
    conn.chat_left(1)
    assert conn._rooms.chat_room(1) is None
