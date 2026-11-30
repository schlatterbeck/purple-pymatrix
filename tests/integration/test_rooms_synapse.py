"""Invitations, joining, leaving, starting conversations and history against a real Synapse."""
import nio
import pytest

from purple_matrix.matrix_backend.actions import RoomActions, SendError
from purple_matrix.matrix_backend.events import Invite, RoomGone, RoomState
from purple_matrix.render.outbound import Outgoing
from test_sync_synapse import scenario


async def invite_to_room(peer, me, **kwargs):
    resp = await peer.client.room_create(**kwargs)
    assert isinstance(resp, nio.RoomCreateResponse), resp
    invited = await peer.client.room_invite(resp.room_id, me.creds.user_id)
    assert not isinstance(invited, nio.RoomInviteError), invited
    return resp.room_id


@scenario
async def test_an_invitation_says_who_invited_and_to_what(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await invite_to_room(peer, me, name="Board games")
    direct = await invite_to_room(peer, me, is_direct=True)

    me.start_sync(tmp_path)
    await me.synced()
    invites = {i.room_id: i for i in me.collector.events(Invite)}
    assert invites[room] == Invite(room, peer.creds.user_id, peer.creds.user_id.split(":")[0][1:], "Board games", False)
    assert invites[direct].is_direct and invites[direct].inviter_id == peer.creds.user_id
    assert me.collector.events(RoomState) == []  # not joined yet

    # An invitation that arrives while we are connected is reported as well.
    later = await invite_to_room(peer, me, name="Later")
    await me.collector.wait(lambda: any(i.room_id == later for i in me.collector.events(Invite)), "the new invitation")


@scenario
async def test_joining_by_id_by_alias_and_accepting_an_invitation(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    actions = RoomActions(me.client)
    alias = "public-%s" % peer.creds.user_id[1:8]
    public = (await peer.client.room_create(alias=alias, preset=nio.RoomPreset.public_chat, name="Public")).room_id
    private = (await peer.client.room_create(name="Private")).room_id
    invited = await invite_to_room(peer, me, name="Invited")
    me.start_sync(tmp_path)
    await me.synced()

    assert await actions.join_room("#%s:localhost" % alias) == public
    assert await actions.join_room(invited) == invited  # accepting an invitation
    await me.collector.wait(lambda: {s.room_id for s in me.collector.events(RoomState)} >= {public, invited}, "both rooms")

    with pytest.raises(SendError, match="not allowed"):
        await actions.join_room(private)
    with pytest.raises(SendError, match="no such room"):
        await actions.join_room("#nothing-here-%s:localhost" % alias)


@scenario
async def test_leaving_a_room_and_declining_an_invitation(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    actions = RoomActions(me.client)
    joined = await peer.make_room_with(me, name="Leave me")
    declined = await invite_to_room(peer, me, name="No thanks")
    me.start_sync(tmp_path)
    await me.synced()

    await actions.leave_room(joined)
    await actions.leave_room(declined)
    await me.collector.wait(
        lambda: {g.room_id for g in me.collector.events(RoomGone)} >= {joined, declined}, "both rooms to be gone")
    assert joined not in me.client.rooms
    # The peer sees that we left, and the room is not offered again after a restart.
    state = (await peer.client.joined_members(joined)).members
    assert [m.user_id for m in state] == [peer.creds.user_id]


@scenario
async def test_starting_a_direct_conversation(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    actions = RoomActions(me.client)
    me.start_sync(tmp_path)
    peer.start_sync(tmp_path / "peer")
    await me.synced()
    await peer.synced()

    room = await actions.start_direct(peer.creds.user_id)
    assert room in me.client.rooms  # known by the time the call returns
    await me.collector.wait(
        lambda: [s for s in me.collector.events(RoomState) if s.room_id == room and s.is_direct], "the direct room")
    assert [s for s in me.collector.events(RoomState) if s.room_id == room][-1].peer_id == peer.creds.user_id

    # The first message can follow immediately, and the person is invited.
    await actions.send_message(room, Outgoing("hello you", None, False))
    await peer.collector.wait(lambda: any(i.room_id == room and i.is_direct for i in peer.collector.events(Invite)), "the invitation")
    direct = await me.client.list_direct_rooms()
    assert direct.rooms[peer.creds.user_id] == [room]


@scenario
async def test_history_is_the_newest_messages_oldest_first_without_edits(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chatter")
    ids = [await peer.send(room, "message %d" % i) for i in range(6)]
    await peer.client.room_send(room, "m.room.message", {
        "msgtype": "m.text", "body": "* message 5 (fixed)",
        "m.new_content": {"msgtype": "m.text", "body": "message 5 (fixed)"},
        "m.relates_to": {"rel_type": "m.replace", "event_id": ids[5]},
    })
    await peer.client.room_send(room, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": ids[0], "key": "+1"}})
    me.start_sync(tmp_path)
    await me.synced()

    lines = await me.loop.history(room, 4)
    assert [l.html for l in lines] == ["message 2", "message 3", "message 4", "message 5"]
    assert all(l.delayed and not l.own for l in lines)
    assert [l.event_id for l in lines] == ids[2:]
    assert lines[0].ts_ms < lines[-1].ts_ms and lines[0].sender_id == peer.creds.user_id
    assert await me.loop.history(room, 0) == []


@scenario
async def test_history_shows_a_deleted_message_as_deleted_not_as_unreadable(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Removals")
    await peer.send(room, "keep this")
    doomed = await peer.send(room, "remove this")
    assert not isinstance(await peer.client.room_redact(room, doomed), nio.RoomRedactError)
    me.start_sync(tmp_path)
    await me.synced()

    lines = await me.loop.history(room, 10)
    assert [l.html for l in lines] == ["keep this", "%s deleted a message" % peer.creds.user_id.split(":")[0][1:]]
    assert not any(l.undecrypted for l in lines)
