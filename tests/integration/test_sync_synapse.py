"""The sync loop against a real Synapse: rooms, live messages, catch-up after a restart."""
import asyncio
import json
import urllib.request

import nio
import pytest

from purple_matrix.matrix_backend.events import Line, RoomGone, RoomState, SyncComplete
from purple_matrix.matrix_backend.session import AccountConfig, MatrixSession
from purple_matrix.matrix_backend.sync import StateStore, SyncLoop


async def login(synapse, name):
    synapse.register(name, "pw")
    session = MatrixSession(AccountConfig("@%s:localhost" % name, "pw", synapse.url, "pytest"))
    return session, await session.connect()


class Collector:
    def __init__(self):
        self.batches = []
        self.task = None  # the sync task; its failure ends every wait
        self._changed = asyncio.Event()

    async def deliver(self, batch):
        self.batches.append(batch)
        self._changed.set()

    def events(self, kind):
        return [e for batch in self.batches for e in batch if isinstance(e, kind)]

    def lines(self):
        return self.events(Line)

    async def wait(self, predicate, what, timeout=20):
        async def poll():
            while not predicate():
                if self.task is not None and self.task.done():
                    self.task.result()  # raises the failure of the sync loop
                    raise AssertionError("the sync loop ended")
                self._changed.clear()
                waiting = [asyncio.ensure_future(self._changed.wait())]
                if self.task is not None:
                    waiting.append(self.task)
                await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                waiting[0].cancel()

        try:
            await asyncio.wait_for(poll(), timeout)
        except asyncio.TimeoutError:
            raise AssertionError("timed out waiting for %s; got %r" % (what, self.batches)) from None


class Account:
    """A logged-in user, optionally running a SyncLoop."""

    def __init__(self, session, creds):
        self.session, self.creds, self.client = session, creds, session.client
        self.collector = Collector()
        self.task = None
        self.loop = None

    def start_sync(self, store_dir, show_reactions=True):
        self.loop = SyncLoop(self.client, self.creds.user_id, self.creds.device_id, StateStore(store_dir),
                             self.collector.deliver, show_reactions)
        self.task = self.collector.task = asyncio.create_task(self.loop.run())
        return self.task

    async def stop_sync(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    async def synced(self):
        await self.collector.wait(lambda: self.collector.events(SyncComplete), "the first sync")

    async def send(self, room_id, body, **content):
        resp = await self.client.room_send(room_id, "m.room.message", {"msgtype": "m.text", "body": body, **content})
        assert isinstance(resp, nio.RoomSendResponse), resp
        return resp.event_id

    async def make_room_with(self, other, **kwargs):
        """Create a room, invite ``other`` and let them join."""
        resp = await self.client.room_create(invite=[other.creds.user_id], **kwargs)
        assert isinstance(resp, nio.RoomCreateResponse), resp
        joined = await other.client.join(resp.room_id)
        assert isinstance(joined, nio.JoinResponse), joined
        return resp.room_id

    def set_direct(self, mapping):
        request = urllib.request.Request(
            "%s/_matrix/client/v3/user/%s/account_data/m.direct" % (self.creds.homeserver, self.creds.user_id.replace("@", "%40").replace(":", "%3A")),
            data=json.dumps(mapping).encode(), method="PUT",
            headers={"Authorization": "Bearer " + self.creds.access_token, "Content-Type": "application/json"},
        )
        urllib.request.urlopen(request).read()


def scenario(fn):
    """Run an async test body; closes every session it logged in."""

    def wrapper(synapse, tmp_path):
        async def main():
            accounts = []

            async def user(name):
                session, creds = await login(synapse, "%s-%s" % (name, fn.__name__.replace("test_", "")[:24].replace("_", "")))
                account = Account(session, creds)
                accounts.append(account)
                return account

            try:
                await fn(user, tmp_path)
            finally:
                for account in accounts:
                    if account.task and not account.task.done():
                        await account.stop_sync()
                    await account.session.close()

        asyncio.run(main())

    wrapper.__name__ = fn.__name__
    return wrapper


@scenario
async def test_first_sync_lists_rooms_but_does_not_replay_their_history(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Lunch club", topic="tacos on friday")
    await peer.send(room, "an old message")

    me.start_sync(tmp_path)
    await me.synced()

    assert me.collector.lines() == []
    (state,) = me.collector.events(RoomState)
    assert (state.room_id, state.name, state.topic, state.is_direct) == (room, "Lunch club", "tacos on friday", False)
    assert {m.user_id for m in state.members} == {me.creds.user_id, peer.creds.user_id}
    assert state.own_label == me.creds.user_id.split(":")[0][1:]
    assert isinstance(me.collector.batches[-1][-1], SyncComplete)


@scenario
async def test_live_messages_carry_author_time_and_ownership(user, tmp_path):
    me, peer, phone = await user("me"), await user("peer"), await user("me2")
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path)
    await me.synced()

    await peer.send(room, "hello <world> & friends")
    await me.collector.wait(lambda: me.collector.lines(), "the message")
    (line,) = me.collector.lines()
    assert (line.kind, line.html, line.own, line.delayed) == ("message", "hello &lt;world&gt; &amp; friends", False, False)
    assert line.sender_id == peer.creds.user_id and line.sender_label == peer.creds.user_id.split(":")[0][1:]
    assert line.room_id == room and line.ts_ms > 1_600_000_000_000

    # The same account writing from another device shows up as "own".
    me_other_device = MatrixSession(AccountConfig(me.creds.user_id, "pw", me.creds.homeserver, "second device"))
    other = Account(me_other_device, await me_other_device.connect())
    try:
        await other.send(room, "from my phone")
        await me.collector.wait(lambda: len(me.collector.lines()) == 2, "the own message")
        assert me.collector.lines()[1].own is True
    finally:
        await other.session.close()


@scenario
async def test_restart_delivers_what_was_missed_and_nothing_twice(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path)
    await me.synced()
    await peer.send(room, "seen before the restart")
    await me.collector.wait(lambda: me.collector.lines(), "the first message")
    await me.stop_sync()

    await peer.send(room, "sent while offline")  # delivered by no sync of ours yet

    me.collector = Collector()
    me.start_sync(tmp_path)
    await me.synced()
    assert [(l.html, l.delayed) for l in me.collector.lines()] == [("sent while offline", True)]

    await peer.send(room, "live again")
    await me.collector.wait(lambda: len(me.collector.lines()) == 2, "the live message")
    assert [(l.html, l.delayed) for l in me.collector.lines()][1] == ("live again", False)


@scenario
async def test_a_token_of_another_device_is_not_used(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path)
    await me.synced()
    await me.stop_sync()
    StateStore(tmp_path).save(me.creds.user_id, "SOMEOTHERDEVICE", "garbage")
    await peer.send(room, "while offline")

    me.collector = Collector()
    me.start_sync(tmp_path)
    await me.synced()
    assert me.collector.lines() == []  # a fresh start shows rooms, not history


@scenario
async def test_a_rejected_sync_token_means_a_fresh_start(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    await peer.make_room_with(me, name="Chat")
    StateStore(tmp_path).save(me.creds.user_id, me.creds.device_id, "s0_0_0_0_0_0_0_0_0_0_0")  # looks valid, is not

    me.start_sync(tmp_path)
    await me.synced()
    assert [s.name for s in me.collector.events(RoomState)] == ["Chat"]


@scenario
async def test_direct_rooms_are_recognised_by_account_data_and_by_shape(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    explicit = await peer.make_room_with(me, is_direct=True)
    unnamed_pair = await peer.make_room_with(me)  # not marked direct, but two people and no name
    named_pair = await peer.make_room_with(me, name="Just us, but named")
    me.set_direct({peer.creds.user_id: [explicit]})

    me.start_sync(tmp_path)
    await me.synced()
    states = {s.room_id: s for s in me.collector.events(RoomState)}
    assert (states[explicit].is_direct, states[explicit].peer_id) == (True, peer.creds.user_id)
    assert (states[unnamed_pair].is_direct, states[unnamed_pair].peer_id) == (True, peer.creds.user_id)
    assert states[named_pair].is_direct is False
    assert states[explicit].name == peer.creds.user_id.split(":")[0][1:]  # a direct room is named after the other person


@scenario
async def test_name_topic_and_members_follow_changes(user, tmp_path):
    me, peer, third = await user("me"), await user("peer"), await user("third")
    room = await peer.make_room_with(me, name="Before")
    me.start_sync(tmp_path)
    await me.synced()

    await peer.client.room_put_state(room, "m.room.name", {"name": "After"})
    await peer.client.room_put_state(room, "m.room.topic", {"topic": "new topic"})
    await me.collector.wait(lambda: len(me.collector.lines()) >= 2, "state lines")
    assert [l.html for l in me.collector.lines()] == [
        "%s changed the room name to: After" % peer.creds.user_id.split(":")[0][1:],
        "%s changed the topic to: new topic" % peer.creds.user_id.split(":")[0][1:],
    ]
    latest = me.collector.events(RoomState)[-1]
    assert (latest.name, latest.topic) == ("After", "new topic")

    await peer.client.room_invite(room, third.creds.user_id)
    await third.client.join(room)
    await me.collector.wait(
        lambda: any(third.creds.user_id in {m.user_id for m in s.members} for s in me.collector.events(RoomState)),
        "the new member",
    )
    assert any(l.kind == "membership" and "joined the room" in l.html for l in me.collector.lines()), [(l.kind, l.html) for l in me.collector.lines()]


@scenario
async def test_edits_redactions_reactions_and_media(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path)
    await me.synced()
    name = peer.creds.user_id.split(":")[0][1:]

    original = await peer.send(room, "typo here")
    await peer.client.room_send(room, "m.room.message", {
        "msgtype": "m.text", "body": "* fixed here", "m.new_content": {"msgtype": "m.text", "body": "fixed here"},
        "m.relates_to": {"rel_type": "m.replace", "event_id": original}})
    await peer.client.room_send(room, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": original, "key": "\U0001f44d"}})
    await peer.client.room_send(room, "m.room.message", {"msgtype": "m.image", "body": "cat.png", "url": "mxc://localhost/abc", "info": {"size": 2500}})
    await peer.client.room_redact(room, original)
    await me.collector.wait(lambda: len(me.collector.lines()) >= 5, "five lines")

    assert [l.html for l in me.collector.lines()] == [
        "typo here",
        "\u270e %s (edit): fixed here" % name,
        "%s reacted \U0001f44d to \u201cfixed here\u201d" % name,
        "[image] cat.png (2.5 kB) mxc://localhost/abc",
        "%s deleted a message: \u201cfixed here\u201d" % name,
    ]


@scenario
async def test_reactions_can_be_hidden(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path, show_reactions=False)
    await me.synced()
    target = await peer.send(room, "react to me")
    await peer.client.room_send(room, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": target, "key": "+1"}})
    await peer.send(room, "marker")
    await me.collector.wait(lambda: len(me.collector.lines()) >= 2, "messages")
    assert [l.html for l in me.collector.lines()] == ["react to me", "marker"]


@scenario
async def test_lazy_loaded_members_can_be_completed_on_request(user, tmp_path):
    # Synapse always sends the "heroes" (up to five members) and the timeline holds the recent joins, so it
    # takes a bigger room with a long conversation to see laziness.
    me, peer = await user("me"), await user("peer")
    quiet = [await user("quiet%d" % i) for i in range(6)]
    room = await peer.make_room_with(me, name="Big room")
    for other in quiet:
        await peer.client.room_invite(room, other.creds.user_id)
        await other.client.join(room)
    for i in range(60):  # push the join events out of the (50 event) timeline of the first sync
        await peer.send(room, "only the peer has spoken %d" % i)

    me.start_sync(tmp_path)
    await me.synced()
    (state,) = me.collector.events(RoomState)
    assert state.joined_count == 8 and len(state.members) < 8

    full = await me.loop.fetch_members(room)
    assert {m.user_id for m in full.members} == {a.creds.user_id for a in [me, peer, *quiet]}


@scenario
async def test_leaving_a_room_reports_it_gone(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Chat")
    me.start_sync(tmp_path)
    await me.synced()
    await me.client.room_leave(room)
    await me.collector.wait(lambda: me.collector.events(RoomGone), "the room to be gone")
    assert me.collector.events(RoomGone)[0].room_id == room
