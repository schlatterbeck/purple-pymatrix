"""Invitations, joining, leaving, new conversations and history through the real plugin
(libpurple core in the headless harness -> host -> Pgi -> Python -> Synapse)."""
import time

import nio

from purple_matrix.matrix_backend.events import Invite  # noqa: F401
from test_plugin_rooms import (  # noqa: F401
    DELAYED, ERROR, RECV, SEND, SYSTEM, listing_rows, ensure_user, eventually, harness, installed_plugin, open_chat,
    listing, peer_messages, run, say, with_user,
)


def peer_create(synapse, peer_name, me_id, **kwargs):
    """The peer creates a room and invites the plugin's user; returns its id."""

    async def side(peer):
        resp = await peer.client.room_create(**kwargs)
        assert isinstance(resp, nio.RoomCreateResponse), resp
        if me_id is not None:
            await peer.client.room_invite(resp.room_id, me_id)
        return resp.room_id

    return run(synapse, peer_name, side)


def members_of(synapse, peer_name, room):
    async def look(peer):
        resp = await peer.client.joined_members(room)
        return sorted(m.user_id for m in resp.members)

    return run(synapse, peer_name, look)


def test_an_invitation_is_a_dialog_and_accepting_opens_the_chat(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "inv-me"), "inv-peer"
    h = harness(me_id)
    h.ready()
    room = peer_create(synapse, peer_name, me_id, name="Board games")

    ask = h.wait_for(lambda l: l[0] == "REQUEST" and "Board games" in (l[1] + l[2]), "the invitation dialog")
    assert peer_name in ask[1] + ask[2]
    h.command("answer 0")  # accept
    h.wait_for(lambda l: l[0] == "JOINED" and l[2] == room, "the chat to open")
    say(synapse, peer_name, room, "welcome")
    h.wait_for(lambda l: l[0] == "CHAT" and l[4] == "welcome", "a message in the new chat")
    assert me_id in members_of(synapse, peer_name, room)

    # ... and the whole way through from the client alone: talk, then leave from the buddy list menu.
    h.command("chat %s thanks for having me" % room)
    eventually(lambda: peer_messages(synapse, peer_name, room, me_id), lambda m: [x["body"] for x in m] == ["thanks for having me"], "our message")
    h.command("menu chat " + room)
    h.wait_for(lambda l: l[0] == "REQUEST" and "Board games" in l[1] and "Leave" in l[1], "the confirmation")
    h.command("answer 0")
    eventually(lambda: members_of(synapse, peer_name, room), lambda m: m == [peer_id(peer_name)], "us to be gone")
    listing(h, wait_for=lambda rows: ("chat", room) not in rows)
    h.stop()


def test_declining_an_invitation_leaves_the_room(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "dec-me"), "dec-peer"
    room = peer_create(synapse, peer_name, me_id, name="Not for me")
    h = harness(me_id)  # the invitation is waiting when we connect
    h.ready()
    h.wait_for(lambda l: l[0] == "REQUEST" and "Not for me" in (l[1] + l[2]), "the invitation dialog")
    h.command("answer 1")  # decline
    eventually(lambda: members_of(synapse, peer_name, room), lambda m: m == ["@%s:localhost" % peer_name], "the invitation to be refused")
    assert h.kind("JOINED") == []
    h.stop()


def test_a_direct_invitation_becomes_a_conversation_with_that_person(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "dinv-me"), "dinv-peer"
    h = harness(me_id)
    h.ready()
    room = peer_create(synapse, peer_name, me_id, is_direct=True)
    ask = h.wait_for(lambda l: l[0] == "REQUEST" and peer_name in l[1] + l[2], "the invitation dialog")
    assert "conversation" in ask[1] + ask[2]
    h.command("answer 0")
    eventually(lambda: members_of(synapse, peer_name, room), lambda m: len(m) == 2, "us to join")
    say(synapse, peer_name, room, "hi there")
    got = h.wait_for(lambda l: l[0] == "IM" and "hi there" in l[4], "the message as an IM")
    assert got[1] == peer_name
    assert listing(h) == {("buddy", peer_id(peer_name)): peer_name}  # the person, no chat for the direct room
    h.stop()


def test_joining_by_alias_and_by_id(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "join-me"), "join-peer"
    alias = "public-join-room"
    public = peer_create(synapse, peer_name, None, alias=alias, name="Public", preset=nio.RoomPreset.public_chat)
    h = harness(me_id)
    h.ready()

    h.command("join #%s:localhost" % alias)
    h.wait_for(lambda l: l[0] == "JOINED" and l[2] == public, "the chat of the alias")
    assert me_id in members_of(synapse, peer_name, public)

    h.command("join #no-such-room-here:localhost")
    failed = h.wait_for(lambda l: l[0] == "NOTIFY" and l[1] == "error" and "no-such-room" in l[2], "the failure")
    assert "no such room" in failed[3]
    h.wait_for(lambda l: l[0] == "JOINFAILED" and "no-such-room" in l[1], "libpurple to hear of it")

    h.command("join Lunch club")
    h.wait_for(lambda l: l[0] == "NOTIFY" and l[1] == "error" and "Lunch club" in l[2] and "room ID" in l[3], "the explanation for a name")
    h.stop()


def test_leaving_from_the_buddy_list_menu(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "leave-me"), "leave-peer"
    room = peer_create(synapse, peer_name, me_id, name="Goodbye")
    run(synapse, "leave-me", lambda me: me.client.join(room))
    h = harness(me_id)
    h.ready()
    open_chat(h, room)

    h.command("menu chat " + room)
    h.wait_for(lambda l: l[0] == "MENU" and l[1] == "Leave Room", "the menu entry")
    ask = h.wait_for(lambda l: l[0] == "REQUEST" and "Goodbye" in l[1], "the confirmation")
    assert ask[3] == "Leave|Cancel"
    h.command("answer 1")  # cancel: nothing happens
    assert members_of(synapse, peer_name, room) == sorted([me_id, "@%s:localhost" % peer_name])

    h.command("menu chat " + room)
    h.wait_for(lambda l: l[0] == "REQUEST" and "Goodbye" in l[1] and l is not ask, "the second confirmation")
    h.command("answer 0")
    eventually(lambda: members_of(synapse, peer_name, room), lambda m: m == ["@%s:localhost" % peer_name], "us to be gone")
    assert (("chat", room)) not in listing(h, wait_for=lambda rows: ("chat", room) not in rows)
    h.stop()


def test_the_first_message_to_a_new_person_starts_an_encrypted_conversation(synapse, harness, jspeer_factory):
    me_id = ensure_user(synapse, "new-me")
    peer = jspeer_factory("new-peer")
    h = harness(me_id)
    h.ready()
    h.command("send %s hello, new friend" % peer.user_id)
    h.command("send %s and a second line right after" % peer.user_id)
    h.wait_for(lambda l: l[0] == "IM" and l[4] == "hello, new friend", "the local echo")
    h.wait_for(lambda l: l[0] == "IM" and int(l[3], 16) & SYSTEM and "invited" in l[4], "the notice about the invitation")

    invite = peer.wait_for(lambda e: e.get("event") == "invite", "the invitation")
    peer.call("join", room_id=invite["room_id"])
    for body in ("hello, new friend", "and a second line right after"):
        peer.wait_for(lambda e, body=body: e.get("event") == "message" and e["body"] == body, "the message " + body)
    first, second = (next(m for m in peer.messages() if m["body"] == body) for body in ("hello, new friend", "and a second line right after"))
    assert first["room_id"] == second["room_id"] == invite["room_id"] and first["encrypted"] and second["encrypted"]  # one room

    # Later messages go to the same room, and the peer's answer arrives as an IM.
    h.command("send %s third" % peer.user_id)
    peer.wait_for(lambda e: e.get("event") == "message" and e["body"] == "third", "the third message")
    assert {m["room_id"] for m in peer.messages()} == {invite["room_id"]}
    peer.call("send", room_id=invite["room_id"], body="got them all")
    h.wait_for(lambda l: l[0] == "IM" and l[4] == "got them all" and int(l[3], 16) & RECV, "the answer")
    h.stop()


def test_matrix_people_stay_visible_when_offline_buddies_are_hidden(synapse, harness):
    """Matrix has no presence: a buddy must not disappear with Pidgin's "show offline buddies" off."""
    me_id = ensure_user(synapse, "vis-me")
    rooms = setup_rooms(synapse, "vis-me", "vis-peer") if False else None
    from test_plugin_rooms import setup_rooms as setup
    _group, direct = setup(synapse, "vis-me", "vis-peer")
    h = harness(me_id)
    h.ready()
    rows = listing_rows(h)
    buddy = [r for r in rows if r[0] == "buddy" and r[1] == "@vis-peer:localhost"]
    assert len(buddy) == 1
    assert buddy[0][3] == "show-offline"  # Pidgin and Finch show such a buddy even when offline ones are hidden
    assert not any(r[0] == "buddy" and r[1] == "@vis-peer:localhost" and r[3] == "hide" for r in rows)
    h.stop()


def peer_id(name):
    return "@%s:localhost" % name


def test_something_that_is_not_a_matrix_id_cannot_start_a_conversation(synapse, harness):
    h = harness(ensure_user(synapse, "bad-me"))
    h.ready()
    h.command("send somebody hello")
    err = h.wait_for(lambda l: l[0] == "IM" and int(l[3], 16) & ERROR, "the error line")
    assert "not a Matrix ID" in err[4]
    h.stop()


def test_opening_a_conversation_shows_its_recent_history(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "hist-me"), "hist-peer"
    from test_plugin_rooms import setup_rooms
    group, direct = setup_rooms(synapse, "hist-me", peer_name)
    for i in range(4):
        say(synapse, peer_name, group, "group %d" % i)
        say(synapse, peer_name, direct, "direct %d" % i)
    h = harness(me_id)
    h.ready()
    assert h.kind("CHAT") == [] and h.kind("IM") == []  # nothing until a window opens

    from test_plugin_rooms import setup_rooms as setup
    async def my_other_device(me):
        await me.send(group, "mine in the group")

    run(synapse, "hist-me", my_other_device)
    open_chat(h, group)
    h.wait_for(lambda l: l[0] == "CHAT" and l[4] == "group 3", "the history of the chat")
    mine = h.wait_for(lambda l: l[0] == "CHAT" and l[4] == "mine in the group", "our own line in the chat history")
    assert int(mine[3], 16) & SEND and not int(mine[3], 16) & RECV
    chat = [l for l in h.kind("CHAT") if l[4].startswith("group")]
    assert [l[4] for l in chat] == ["group %d" % i for i in range(4)]
    assert all(int(l[3], 16) & DELAYED and int(l[3], 16) & RECV and l[2] == peer_name for l in chat)

    h.command("open " + peer_id(peer_name))
    h.wait_for(lambda l: l[0] == "IM" and l[4] == "direct 3", "the history of the IM")
    assert [l[4] for l in h.kind("IM") if l[4].startswith("direct")] == ["direct %d" % i for i in range(4)]

    # A live message is not repeated by the history, and the history is not repeated by a second open.
    say(synapse, peer_name, group, "group live")
    h.wait_for(lambda l: l[0] == "CHAT" and l[4] == "group live", "the live message")
    assert [l[4] for l in h.kind("CHAT")].count("group live") == 1
    h.stop()


def test_closing_and_reopening_an_im_shows_its_history_again(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "reopen-me"), "reopen-peer"
    from test_plugin_rooms import setup_rooms
    _group, direct = setup_rooms(synapse, "reopen-me", peer_name)
    for i in range(3):
        say(synapse, peer_name, direct, "direct %d" % i)
    h = harness(me_id)
    h.ready()

    h.command("open " + peer_id(peer_name))
    h.wait_for(lambda l: l[0] == "IM" and l[4] == "direct 2", "the history of the IM")
    h.command("close " + peer_id(peer_name))
    eventually(lambda: h.kind("CLOSED"), lambda rows: len(rows) == 1, "the window to close")
    h.command("open " + peer_id(peer_name))
    eventually(lambda: [l for l in h.kind("IM") if l[4] == "direct 2"], lambda rows: len(rows) == 2, "the history a second time")
    assert [l[4] for l in h.kind("IM") if l[4].startswith("direct")] == ["direct 0", "direct 1", "direct 2"] * 2
    h.stop()


def test_our_own_messages_in_an_im_are_marked_as_sent_even_from_history(synapse, harness):
    """History of a direct conversation must not label our messages as received ones (red in Pidgin)."""
    me_id, peer_name = ensure_user(synapse, "own-im-me"), "own-im-peer"
    from test_plugin_rooms import setup_rooms, with_user

    _group, direct = setup_rooms(synapse, "own-im-me", peer_name)

    async def my_other_device(me):
        await me.send(direct, "sent from my phone")

    say(synapse, peer_name, direct, "hello")
    run(synapse, "own-im-me", my_other_device)

    h = harness(me_id)
    h.ready()
    h.command("open " + peer_id(peer_name))  # history of the conversation
    h.wait_for(lambda l: l[0] == "IM" and l[4] == "sent from my phone", "our message from the history")
    ours = h.wait_for(lambda l: l[0] == "IM" and l[4] == "sent from my phone", "our line")
    theirs = h.wait_for(lambda l: l[0] == "IM" and l[4] == "hello", "the other line")
    assert int(ours[3], 16) & SEND and not int(ours[3], 16) & RECV
    assert int(theirs[3], 16) & RECV and not int(theirs[3], 16) & SEND
    h.stop()


def peer_sends_file(synapse, peer_name, room, data, content_type, filename, msgtype):
    import io

    async def side(peer):
        resp, _ = await peer.client.upload(io.BytesIO(data), content_type, filename, filesize=len(data))
        assert isinstance(resp, nio.UploadResponse), resp
        await peer.client.room_send(room, "m.room.message", {
            "msgtype": msgtype, "body": filename, "filename": filename, "url": resp.content_uri,
            "info": {"size": len(data), "mimetype": content_type}})

    run(synapse, peer_name, side)


def test_attachments_are_downloaded_and_images_shown_inline(synapse, harness, tmp_path):
    import base64
    import re
    import urllib.parse

    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    me_id = ensure_user(synapse, "media-me")
    from test_plugin_rooms import setup_rooms as setup
    group, _direct = setup(synapse, "media-me", "media-peer")
    h = harness(me_id)
    h.ready()
    open_chat(h, group)

    peer_sends_file(synapse, "media-peer", group, png, "image/png", "a picture.png", "m.image")
    shown = h.wait_for(lambda l: l[0] == "CHAT" and 'img id="' in l[4], "the image")
    assert "mxc://" not in shown[4]
    href = re.search(r'href="(file://[^"]+)"', shown[4]).group(1)
    path = urllib.parse.unquote(href[len("file://"):])
    assert path.startswith(str(tmp_path / "matrix"))  # the account's directory under the profile
    assert "/media/" in path and open(path, "rb").read() == png

    peer_sends_file(synapse, "media-peer", group, b"just text\n", "text/plain", "notes.txt", "m.file")
    notes = h.wait_for(lambda l: l[0] == "CHAT" and "notes.txt" in l[4], "the file")
    assert 'img id="' not in notes[4]  # not an image: only the link
    href = re.search(r'href="(file://[^"]+)"', notes[4]).group(1)
    assert open(urllib.parse.unquote(href[len("file://"):]), "rb").read() == b"just text\n"
    h.stop()
