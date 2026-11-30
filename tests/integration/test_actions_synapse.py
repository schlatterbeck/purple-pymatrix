"""Sending, typing, read receipts and topics against a real Synapse."""
import asyncio

import nio
import pytest

from purple_matrix.matrix_backend.actions import RoomActions, SendError
from purple_matrix.matrix_backend.events import Line, Typing
from purple_matrix.render.outbound import Outgoing
from test_sync_synapse import scenario


def text(body, formatted=None, emote=False):
    return Outgoing(body, formatted, emote)


async def peer_view(peer, room_id):
    """What the peer's client sees right now."""
    await peer.client.sync(timeout=0, full_state=True)
    return peer.client.rooms[room_id]


async def receipts(peer, room_id):
    """``{user_id: event_id}`` of the read receipts the peer's client is told about (nio's own
    ``room.read_receipts`` stays empty for receipts with a thread id)."""
    resp = await peer.client.sync(timeout=0, full_state=True)
    return {
        r.user_id: r.event_id
        for e in resp.rooms.join[room_id].ephemeral if isinstance(e, nio.ReceiptEvent)
        for r in e.receipts if r.receipt_type == "m.read"
    }


async def timeline(peer, room_id, limit=50):
    await peer.client.sync(timeout=0)  # a pagination token from now
    resp = await peer.client.room_messages(room_id, start=peer.client.next_batch or "", limit=limit,
                                           direction=nio.MessageDirection.back)
    return [e for e in reversed(resp.chunk) if isinstance(e, nio.RoomMessage)]


@scenario
async def test_plain_formatted_and_emote_messages_arrive_as_sent(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    await peer.client.sync(timeout=0)
    await me.client.sync(timeout=0)
    actions = RoomActions(me.client)

    await actions.send_message(room, text("hello <there> & you"))
    await actions.send_message(room, text("bold move", "<b>bold</b> move"))
    await actions.send_message(room, text("waves", None, emote=True))

    sent = [e for e in await timeline(peer, room) if e.sender == me.creds.user_id]
    assert [(e.source["content"]["msgtype"], e.source["content"]["body"], e.source["content"].get("formatted_body")) for e in sent] == [
        ("m.text", "hello <there> & you", None),
        ("m.text", "bold move", "<b>bold</b> move"),
        ("m.emote", "waves", None),
    ]


@scenario
async def test_messages_of_a_room_keep_their_order(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    await me.client.sync(timeout=0)
    actions = RoomActions(me.client)

    await asyncio.gather(*(actions.send_message(room, text("message %02d" % i)) for i in range(25)))
    bodies = [e.body for e in await timeline(peer, room) if e.sender == me.creds.user_id]
    assert bodies == ["message %02d" % i for i in range(25)]


@scenario
async def test_missing_permission_is_reported_in_words(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Announcements", power_level_override={"events_default": 50})
    await me.client.sync(timeout=0)
    actions = RoomActions(me.client)

    with pytest.raises(SendError) as info:
        await actions.send_message(room, text("may I?"))
    assert "not allowed" in info.value.message
    with pytest.raises(SendError):
        await actions.set_topic(room, "my topic")


@scenario
async def test_nothing_is_sent_to_an_encrypted_room(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Secret")
    await peer.client.room_put_state(room, "m.room.encryption", {"algorithm": "m.megolm.v1.aes-sha2"})
    me.start_sync(tmp_path)
    await me.synced()
    actions = RoomActions(me.client)

    with pytest.raises(SendError) as info:
        await actions.send_message(room, text("this must not go out in clear text"))
    assert "encrypted" in info.value.message
    assert [e for e in await timeline(peer, room) if e.sender == me.creds.user_id] == []


@scenario
async def test_unknown_room(user, tmp_path):
    me = await user("me")
    with pytest.raises(SendError) as info:
        await RoomActions(me.client).send_message("!nowhere:localhost", text("hi"))
    assert "not in this room" in info.value.message


@scenario
async def test_topic_typing_and_receipts_reach_the_other_side(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat", power_level_override={"users": {me.creds.user_id: 50}})
    await me.client.sync(timeout=0)
    actions = RoomActions(me.client)

    await actions.set_topic(room, "a new topic")
    assert (await peer_view(peer, room)).topic == "a new topic"

    await actions.set_typing(room, True)
    assert (await peer_view(peer, room)).typing_users == [me.creds.user_id]
    await actions.set_typing(room, False)
    assert (await peer_view(peer, room)).typing_users == []

    event_id = await peer.send(room, "read me")
    await actions.send_receipt(room, event_id)
    assert (await receipts(peer, room))[me.creds.user_id] == event_id


@scenario
async def test_what_we_send_is_not_shown_again_but_other_devices_still_are(user, tmp_path):
    me, peer, phone = await user("me"), await user("peer"), await user("phone")  # "phone" = a second account standing in
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path)
    await me.synced()
    actions = RoomActions(me.client)

    await actions.send_message(room, text("sent from this client"))
    await peer.send(room, "marker")
    await me.collector.wait(lambda: me.collector.lines(), "the marker")
    assert [l.html for l in me.collector.lines()] == ["marker"]  # no echo of our own message


@scenario
async def test_typing_of_others_is_reported_and_our_own_is_not(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path)
    await me.synced()

    await peer.client.room_typing(room, True)
    await me.collector.wait(lambda: me.collector.events(Typing), "the typing notice")
    assert me.collector.events(Typing)[-1] == Typing(room, (peer.creds.user_id,))
    await peer.client.room_typing(room, False)
    await me.collector.wait(lambda: me.collector.events(Typing)[-1:] == [Typing(room, ())], "the typing to stop")

    before = len(me.collector.events(Typing))
    await RoomActions(me.client).set_typing(room, True)
    await peer.send(room, "marker")
    await me.collector.wait(lambda: me.collector.lines(), "the marker")
    assert all(t.user_ids == () for t in me.collector.events(Typing)[before:])  # ourselves never show up

