"""conversation.py: rooms as libpurple chats and IMs, driven by the backend's events."""
import pytest
from gi.repository import GLib, Pgi

from purple_matrix.conversation import ENCRYPTED_NOTICE, TYPING_NOTICE_SECONDS, RoomManager
from purple_matrix.matrix_backend.events import (
    Attachment,
    Invite,
    Member,
    RoomGone,
    SyncComplete,
    Typing,
)

from fakes import FakeConnection, line, room_state


class Harness:
    def __init__(self, history=False):
        self.connection = FakeConnection()
        self.members_requests = []
        self.history_requests = []
        self.history = history
        self.synced = 0
        self.rooms = RoomManager(
            self.connection, self.members_requests.append, self._synced, self._request_history
        )

    def _synced(self):
        self.synced += 1

    def _request_history(self, room_id):
        self.history_requests.append(room_id)
        return self.history


@pytest.fixture
def h():
    return Harness()


def test_rooms_appear_in_the_buddy_list(h):
    h.rooms.handle([room_state()])
    assert h.connection.called("blist_set_chat") == [("!room:hs", "Room", "Matrix")]


def test_direct_room_is_a_buddy_not_a_chat(h):
    h.rooms.handle([room_state(room_id="!dm:hs", name="Bob", is_direct=True, peer_id="@bob:hs")])
    assert h.connection.called("blist_set_buddy") == [("@bob:hs", "Bob", "Matrix")]
    assert h.connection.called("blist_remove_chat") == [("!dm:hs",)]


def test_joining_opens_a_chat(h):
    members = (Member("@me:hs", "Me", 0), Member("@bob:hs", "Bob", 50))
    h.rooms.handle([room_state(topic="hello", members=members, joined_count=3)])
    assert h.rooms.join_chat("!room:hs") is True
    assert h.connection.called("got_joined_chat") == [(1, "!room:hs")]
    assert h.connection.called("chat_set_nick") == [(1, "Me")]
    assert h.connection.called("chat_set_topic") == [(1, None, "hello")]
    assert h.connection.called("chat_add_user") == [
        (1, "Me", Pgi.ChatUserFlags.NONE, False),
        (1, "Bob", Pgi.ChatUserFlags.OP, False),
    ]
    assert h.members_requests == ["!room:hs"]  # fewer members than the server reports
    assert h.history_requests == ["!room:hs"]


def test_joining_a_direct_room_points_to_the_buddy_list(h):
    h.rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    assert h.rooms.join_chat("!dm:hs") is True
    assert h.connection.called("got_join_chat_failed") == [("!dm:hs",)]
    assert h.connection.called("notify_error")[0][:2] == ("Join room", "Cannot open !dm:hs")


def test_joining_by_alias(h):
    h.rooms.handle([room_state(alias="#room:hs")])
    assert h.rooms.join_chat("#room:hs") is True
    assert h.connection.called("got_joined_chat") == [(1, "!room:hs")]


def test_unknown_room_is_not_joined_by_the_manager(h):
    assert h.rooms.join_chat("!unknown:hs") is False
    assert h.connection.called("got_joined_chat") == []


def test_member_list_updates_an_open_chat(h):
    h.rooms.handle([room_state(members=(Member("@a:hs", "Ann", 0),))])
    h.rooms.join_chat("!room:hs")
    h.rooms.apply_members(room_state(topic="new", members=(
        Member("@a:hs", "Anna", 0), Member("@b:hs", "Ben", 0))))
    assert h.connection.called("chat_set_topic")[-1] == (1, None, "new")
    assert h.connection.called("chat_rename_user") == [(1, "Ann", "Anna")]
    assert h.connection.called("chat_add_user")[-1] == (1, "Ben", Pgi.ChatUserFlags.NONE, False)
    assert h.connection.called("chat_remove_user") == []


def test_removed_member_leaves_the_user_list(h):
    h.rooms.handle([room_state(members=(Member("@a:hs", "Ann", 0),))])
    h.rooms.join_chat("!room:hs")
    h.rooms.apply_members(room_state())
    assert h.connection.called("chat_remove_user") == [(1, "Ann", None)]


def test_state_updates_announce_new_members(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.handle([room_state(members=(Member("@b:hs", "Ben", 0),))])
    assert h.connection.called("chat_add_user")[-1] == (1, "Ben", Pgi.ChatUserFlags.NONE, True)


def test_invites_are_reported_and_remembered(h):
    h.rooms.handle([Invite("!new:hs", "@bob:hs", "Bob", "Lounge", False)])
    assert h.connection.called("got_chat_invite") == [
        ("Lounge", "Bob", "Accepting joins the room, declining refuses the invitation.", "!new:hs")
    ]
    assert h.rooms.invite("!new:hs") is not None
    assert h.rooms.take_invite("!new:hs").room_id == "!new:hs"
    assert h.rooms.invite("!new:hs") is None


def test_direct_invite_has_its_own_text(h):
    h.rooms.handle([Invite("!new:hs", "@bob:hs", "Bob", None, True)])
    name, _inviter, text, _room = h.connection.called("got_chat_invite")[0]
    assert name == "Bob"
    assert text.startswith("A private conversation")


def test_invites_for_known_rooms_are_ignored(h):
    h.rooms.handle([room_state()])
    h.rooms.handle([Invite("!room:hs", "@bob:hs", "Bob", "Room", False)])
    assert h.connection.called("got_chat_invite") == []


def test_leaving_a_room_closes_its_chat(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.handle([RoomGone("!room:hs")])
    assert h.connection.called("got_chat_left") == [(1,)]
    assert h.connection.called("blist_remove_chat") == [("!room:hs",)]
    assert h.connection.called("blist_prune_buddies") == [("Matrix", [])]


def test_first_sync_prunes_old_chats_and_buddies(h):
    h.rooms.handle([room_state()])
    h.rooms.handle([SyncComplete()])
    assert h.connection.called("blist_prune_chats") == [(["!room:hs"],)]
    assert h.connection.called("blist_prune_buddies") == [("Matrix", [])]
    assert h.synced == 1


def test_incoming_im_uses_got_im(h):
    h.rooms.handle([room_state(room_id="!dm:hs", name="Bob", is_direct=True, peer_id="@bob:hs")])
    h.rooms.handle([line(room_id="!dm:hs", event_id="e9", html="hello")])
    assert h.connection.called("got_im") == [
        ("@bob:hs", "hello", Pgi.MessageFlags.RECV, 1_700_000_000)
    ]
    assert h.rooms.take_receipt("!dm:hs") == "e9"
    assert h.rooms.take_receipt("!dm:hs") is None


def test_own_im_line_is_written_not_received(h):
    h.rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs", own_label="Alice")])
    h.rooms.handle([line(room_id="!dm:hs", own=True)])
    assert h.connection.called("im_write") == [
        ("@bob:hs", "Alice", "hi", Pgi.MessageFlags.SEND | Pgi.MessageFlags.REMOTE_SEND, 1_700_000_000)
    ]


def test_im_system_line_uses_write_system(h):
    h.rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    h.rooms.handle([line(room_id="!dm:hs", kind="system", html="joined")])
    assert h.connection.called("im_write_system") == [
        ("@bob:hs", "joined", Pgi.MessageFlags.NONE, 1_700_000_000)
    ]


def test_chat_message_opens_the_window(h):
    h.rooms.handle([room_state(own_label="Alice")])
    h.rooms.handle([line(html="hello", sender_label="Bob")])
    assert h.connection.called("got_joined_chat") == [(1, "!room:hs")]
    assert h.connection.called("got_chat_in") == [
        (1, "Bob", "hello", Pgi.MessageFlags.RECV, 1_700_000_000)
    ]


def test_membership_lines_do_not_open_a_chat(h):
    h.rooms.handle([room_state()])
    h.rooms.handle([line(kind="membership", html="joined")])
    assert h.connection.called("got_joined_chat") == []
    assert h.connection.called("got_chat_in") == []


def test_chat_system_lines_go_to_write_system(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.handle([line(kind="system", html="topic changed")])
    assert h.connection.called("chat_write_system") == [
        (1, "topic changed", Pgi.MessageFlags.NONE, 1_700_000_000)
    ]


def test_late_line_without_a_window_is_dropped(h):
    h.rooms.handle([room_state()])
    h.rooms.handle([line(late=True)])
    assert h.connection.called("got_joined_chat") == []
    assert h.connection.called("got_chat_in") == []


def test_lines_for_unknown_rooms_are_dropped(h):
    h.rooms.handle([line(room_id="!missing:hs")])
    assert h.connection.calls == []


def test_history_is_shown_before_waiting_lines():
    h = Harness(history=True)
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.handle([line(event_id="e2", html="later")])
    assert h.connection.called("got_chat_in") == []  # waits for the history
    h.rooms.show_history("!room:hs", [line(event_id="e1", html="earlier")])
    assert [args[2] for args in h.connection.called("got_chat_in")] == ["earlier", "later"]


def test_history_skips_lines_already_shown_live():
    h = Harness(history=True)
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    live = line(event_id="e1", html="live")
    h.rooms.handle([live])
    h.rooms.show_history("!room:hs", [live])
    assert [args[2] for args in h.connection.called("got_chat_in")] == ["live"]


def test_undecrypted_history_line_is_replaced_by_the_real_one():
    h = Harness(history=True)
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.show_history("!room:hs", [line(event_id="e1", html="placeholder", undecrypted=True)])
    h.rooms.handle([line(event_id="e1", html="real")])
    assert [args[2] for args in h.connection.called("got_chat_in")] == ["placeholder", "real"]


def test_history_for_a_closed_window_is_ignored():
    h = Harness(history=True)
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.chat_left(1)
    h.rooms.show_history("!room:hs", [line(html="ignored")])
    assert h.connection.called("got_chat_in") == []


def test_attachment_is_linked_and_an_image_shown_inline(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.handle([line(html="", attachment=Attachment("/tmp/pic.png", "pic.png", True))])
    (html,) = [args[2] for args in h.connection.called("got_chat_in")]
    assert html == '<img id="7"> <a href="file:///tmp/pic.png">pic.png</a>'
    assert h.connection.called("add_image") == [("/tmp/pic.png",)]
    assert h.connection.called("release_image") == [(7,)]


def test_non_image_attachment_is_only_a_link(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.handle([line(html="", attachment=Attachment("/tmp/doc.pdf", "doc.pdf", False))])
    (html,) = [args[2] for args in h.connection.called("got_chat_in")]
    assert html == '<a href="file:///tmp/doc.pdf">doc.pdf</a>'
    assert h.connection.called("add_image") == []


def test_image_that_cannot_be_loaded_falls_back_to_the_link(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.connection.fail_on["add_image"] = GLib.Error("no image")
    h.rooms.handle([line(html="", attachment=Attachment("/tmp/pic.png", "pic.png", True))])
    (html,) = [args[2] for args in h.connection.called("got_chat_in")]
    assert html == '<a href="file:///tmp/pic.png">pic.png</a>'
    assert h.connection.called("release_image") == []


def test_typing_is_shown_only_in_direct_rooms(h):
    h.rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    h.rooms.handle([Typing("!dm:hs", ("@bob:hs",))])
    assert h.connection.called("got_typing") == [
        ("@bob:hs", TYPING_NOTICE_SECONDS, Pgi.TypingState.TYPING)
    ]
    h.rooms.handle([Typing("!dm:hs", ("@bob:hs",))])
    assert len(h.connection.called("got_typing")) == 1
    h.rooms.handle([Typing("!dm:hs", ())])
    assert h.connection.called("got_typing_stopped") == [("@bob:hs",)]


def test_typing_in_a_chat_is_ignored(h):
    h.rooms.handle([room_state()])
    h.rooms.handle([Typing("!room:hs", ("@bob:hs",))])
    assert h.connection.called("got_typing") == []


def test_echo_chat_shows_our_own_line(h):
    h.rooms.handle([room_state(own_label="Alice")])
    h.rooms.join_chat("!room:hs")
    h.rooms.echo_chat(1, "hello")
    (chat_id, who, html, flags, _ts) = h.connection.called("got_chat_in")[0]
    assert (chat_id, who, html, flags) == (1, "Alice", "hello", Pgi.MessageFlags.SEND)


def test_send_failed_goes_to_the_open_chat(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.send_failed("!room:hs", "hi", "boom")
    (chat_id, text, flags, _ts) = h.connection.called("chat_write_system")[0]
    assert (chat_id, text, flags) == (1, "Not delivered \u201chi\u201d: boom", Pgi.MessageFlags.ERROR)


def test_send_failed_goes_to_the_im_or_the_buddy(h):
    h.rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    h.rooms.send_failed("!dm:hs", "hi", "boom")
    (peer, text, flags, _ts) = h.connection.called("im_write_system")[0]
    assert (peer, flags) == ("@bob:hs", Pgi.MessageFlags.ERROR)
    h.connection.calls.clear()
    h.rooms.send_failed(None, "hi", "boom", who="@bob:hs")
    (peer, text, flags, _ts) = h.connection.called("im_write_system")[0]
    assert peer == "@bob:hs"


def test_send_failed_survives_a_closed_window(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.connection.fail_on["chat_write_system"] = GLib.Error("gone")
    h.rooms.send_failed("!room:hs", "hi", "boom")


def test_encryption_is_announced_once_per_im(h):
    h.rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs", encrypted=True)])
    h.rooms.handle([line(room_id="!dm:hs", event_id="e1")])
    h.rooms.handle([line(room_id="!dm:hs", event_id="e2")])
    announced = [args for args in h.connection.called("im_write_system") if args[1] == ENCRYPTED_NOTICE]
    assert len(announced) == 1
    assert announced[0][0] == "@bob:hs"


def test_encrypted_chat_announces_when_it_opens(h):
    h.rooms.handle([room_state(encrypted=True)])
    h.rooms.join_chat("!room:hs")
    (chat_id, text, _flags, _ts) = h.connection.called("chat_write_system")[0]
    assert (chat_id, text) == (1, ENCRYPTED_NOTICE)


def test_closing_and_reopening_a_chat_gets_a_new_id(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.chat_left(1)
    assert h.rooms.chat_room(1) is None
    assert h.rooms.join_chat("!room:hs") is True
    assert h.connection.called("got_joined_chat") == [(1, "!room:hs"), (2, "!room:hs")]


def test_conversation_room_resolves_chats_and_ims(h):
    h.rooms.handle([
        room_state(),
        room_state(room_id="!dm:hs", is_direct=True, peer_id="@Bob:hs"),
    ])
    assert h.rooms.conversation_room(True, "!room:hs") == "!room:hs"
    assert h.rooms.conversation_room(True, "!missing:hs") is None
    assert h.rooms.conversation_room(False, "@bob:hs") == "!dm:hs"


def test_opening_an_im_asks_for_history_again_after_closing():
    h = Harness(history=True)
    h.rooms.handle([room_state(room_id="!dm:hs", is_direct=True, peer_id="@bob:hs")])
    h.rooms.im_opened("@bob:hs")
    h.rooms.im_closed("@bob:hs")
    h.rooms.im_opened("@bob:hs")
    assert h.history_requests == ["!dm:hs", "!dm:hs"]


def test_joined_room_opens_once_sync_reports_it(h):
    h.rooms.joined("!room:hs")
    assert h.connection.called("got_joined_chat") == []
    h.rooms.handle([room_state()])
    assert h.connection.called("got_joined_chat") == [(1, "!room:hs")]


def test_join_failed_reports_the_reason(h):
    h.rooms.join_failed("!room:hs", "no")
    assert h.connection.called("notify_error") == [("Join room", "Cannot open !room:hs", "no")]
    assert h.connection.called("got_join_chat_failed") == [("!room:hs",)]


def test_announce_new_direct_writes_a_system_line(h):
    h.rooms.announce_new_direct("@bob:hs")
    (peer, text, _flags, _ts) = h.connection.called("im_write_system")[0]
    assert peer == "@bob:hs"
    assert text == "@bob:hs has been invited. They see your messages once they accept."


def test_title_falls_back_to_the_room_id(h):
    h.rooms.handle([room_state(name="Room")])
    assert h.rooms.title("!room:hs") == "Room"
    assert h.rooms.title("!missing:hs") == "!missing:hs"


def test_leaving_an_unknown_room_is_a_no_op(h):
    h.rooms.handle([RoomGone("!missing:hs")])
    assert h.connection.calls == []


def test_line_already_shown_by_the_history_is_not_shown_again():
    h = Harness(history=True)
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.rooms.show_history("!room:hs", [line(event_id="e1", html="history")])
    h.rooms.handle([line(event_id="e1", html="live")])
    assert [args[2] for args in h.connection.called("got_chat_in")] == ["history"]


def test_image_without_an_id_is_only_linked(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.connection.add_image_result = 0
    h.rooms.handle([line(html="", attachment=Attachment("/tmp/pic.png", "pic.png", True))])
    (html,) = [args[2] for args in h.connection.called("got_chat_in")]
    assert html == '<a href="file:///tmp/pic.png">pic.png</a>'
    assert h.connection.called("release_image") == []


def test_releasing_an_image_failure_is_logged(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.connection.fail_on["release_image"] = GLib.Error("gone")
    h.rooms.handle([line(html="", attachment=Attachment("/tmp/pic.png", "pic.png", True))])
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)


def test_errors_in_one_event_do_not_stop_the_rest(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.connection.fail_on["got_chat_in"] = GLib.Error("gone")
    h.rooms.handle([line(event_id="e1"), line(event_id="e2")])
    assert sum(1 for call in Pgi.calls if call[1] == Pgi.DebugLevel.WARNING) == 2


def test_reconcile_errors_are_logged(h):
    h.rooms.handle([room_state()])
    h.connection.fail_on["blist_set_chat"] = GLib.Error("gone")
    h.rooms.handle([room_state(name="Renamed")])
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)


def test_member_list_errors_are_logged(h):
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.connection.fail_on["chat_add_user"] = GLib.Error("gone")
    h.rooms.apply_members(room_state(members=(Member("@b:hs", "Ben", 0),)))
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)


def test_history_write_error_is_logged():
    h = Harness(history=True)
    h.rooms.handle([room_state()])
    h.rooms.join_chat("!room:hs")
    h.connection.fail_on["got_chat_in"] = GLib.Error("gone")
    h.rooms.show_history("!room:hs", [line()])
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)
