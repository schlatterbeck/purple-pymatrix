"""Rooms and messages through the real plugin: libpurple core (headless harness) -> host -> Pgi -> Python -> Synapse."""
import asyncio
import os
import queue
import shutil
import subprocess
import threading
import urllib.error
from pathlib import Path

import nio
import pytest

from purple_matrix.matrix_backend.session import AccountConfig, MatrixSession
from test_sync_synapse import Account

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(os.environ.get("PYMATRIX_PROFILE", "/tmp/pymatrix-profile"))
HARNESS = ROOT / "build" / "dev" / "harness"

SEND, RECV, SYSTEM, DELAYED, REMOTE_SEND = 0x1, 0x2, 0x4, 0x400, 0x10000


@pytest.fixture(scope="module", autouse=True)
def installed_plugin():
    subprocess.run([str(ROOT / "dev" / "install.sh"), str(PROFILE)], check=True, capture_output=True)


class Harness:
    """The headless libpurple client in ``listen`` mode; lines are tab separated."""

    def __init__(self, profile, synapse, user_id, password="pw"):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        self.process = subprocess.Popen(
            [str(HARNESS), str(profile), synapse.url, user_id, password, "listen"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        self.lines = []
        self._queue = queue.Queue()
        self.stderr = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.stderr.extend(self.process.stderr), daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            fields = line.rstrip("\n").split("\t")
            self.lines.append(fields)
            self._queue.put(fields)

    def wait_for(self, predicate, what, timeout=30):
        """Block until a line satisfies ``predicate``; returns it."""
        seen = [l for l in self.lines if predicate(l)]
        if seen:
            return seen[0]
        deadline = timeout
        while True:
            try:
                fields = self._queue.get(timeout=deadline)
            except queue.Empty:
                raise AssertionError("timed out waiting for %s; output so far: %r; stderr: %s" % (
                    what, self.lines, "".join(self.stderr)[-1500:])) from None
            if predicate(fields):
                return fields

    def ready(self):
        self.wait_for(lambda l: l[0] == "READY", "READY")

    def command(self, text):
        self.process.stdin.write(text + "\n")
        self.process.stdin.flush()

    def stop(self):
        self.command("quit")
        code = self.process.wait(30)
        assert code == 0, "harness exited with %s; stderr: %s" % (code, "".join(self.stderr)[-1500:])

    def kind(self, kind):
        return [l for l in self.lines if l[0] == kind]


@pytest.fixture
def harness(synapse, tmp_path):
    """Starts harness runs that share one profile (so state persists between them)."""
    shutil.copytree(PROFILE / "plugins", tmp_path / "plugins")
    started = []

    def start(user_id, password="pw"):
        h = Harness(tmp_path, synapse, user_id, password)
        started.append(h)
        return h

    yield start
    for h in started:
        if h.process.poll() is None:
            h.process.kill()


def ensure_user(synapse, name):
    try:
        return synapse.register(name, "pw")
    except urllib.error.HTTPError as err:
        if err.code != 400:
            raise
        return "@%s:localhost" % name


async def with_user(synapse, name, fn):
    ensure_user(synapse, name)
    session = MatrixSession(AccountConfig("@%s:localhost" % name, "pw", synapse.url, "test client"))
    account = Account(session, await session.connect())
    try:
        return await fn(account)
    finally:
        await session.close()


def run(synapse, name, fn):
    return asyncio.run(with_user(synapse, name, fn))


def setup_rooms(synapse, me_name, peer_name):
    """A group room and a direct room between the two users; returns ``(group_room, direct_room)``."""

    async def peer_side(peer):
        async def me_side(me):
            group = await peer.make_room_with(me, name="Lunch club", topic="tacos on friday")
            direct = await peer.make_room_with(me, is_direct=True)
            me.set_direct({peer.creds.user_id: [direct]})
            return group, direct

        return await with_user(synapse, me_name, me_side)

    return run(synapse, peer_name, peer_side)


def say(synapse, peer_name, room, text, **content):
    async def send(peer):
        return await peer.send(room, text, **content)

    return run(synapse, peer_name, send)


def listing_rows(h):
    """The buddy list as the harness prints it: ``(kind, id, name, show-offline)`` (duplicates would show)."""
    for _ in range(40):
        before = len(h.kind("BLISTEND"))
        start = len(h.lines)
        h.command("blist")
        for _ in range(100):
            if len(h.kind("BLISTEND")) > before:
                return [(l[1], l[2], l[3], l[4]) for l in h.lines[start:] if l[0] == "BLIST"]
            time.sleep(0.1)
    raise AssertionError("no buddy list; output so far: %r" % h.lines)


def listing(h, wait_for=None):
    """The buddy list as ``{(kind, id): name}``; with ``wait_for`` it is asked again until the predicate holds."""
    for _ in range(40):
        rows = {(kind, id_): name for kind, id_, name, _extra in listing_rows(h)}
        if wait_for is None or wait_for(rows):
            return rows
        time.sleep(0.25)
    raise AssertionError("the buddy list never satisfied the condition: %r" % rows)


def is_chat(text):
    return lambda l: l[0] == "CHAT" and text in l[4]


def test_rooms_fill_the_buddy_list_and_messages_open_conversations(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "rooms-me"), "rooms-peer"
    group, direct = setup_rooms(synapse, "rooms-me", peer_name)
    h = harness(me_id)
    h.ready()

    blist = {(l[1], l[2]): l[3] for l in h.kind("BLIST")}
    assert blist[("chat", group)] == "Lunch club"
    assert blist[("buddy", "@%s:localhost" % peer_name)] == peer_name  # the direct room is an IM, not a chat
    assert ("chat", direct) not in blist
    assert h.kind("CHAT") == [] and h.kind("IM") == []  # history is not replayed

    say(synapse, peer_name, group, "hello <everyone> & friends")
    chat = h.wait_for(is_chat("hello"), "the group message")
    assert chat[1] == "Lunch club"  # conversation title: the room name, not the room id
    assert chat[2] == peer_name
    assert int(chat[3], 16) & RECV
    assert chat[4] == "hello &lt;everyone&gt; &amp; friends"

    say(synapse, peer_name, direct, "psst")
    im = h.wait_for(lambda l: l[0] == "IM" and "psst" in l[4], "the direct message")
    assert im[1] == peer_name and int(im[3], 16) & RECV  # titled with the person's name

    h.command("info " + group)
    info = h.wait_for(lambda l: l[0] == "INFO", "info")
    assert info[1] == "Lunch club" and info[2] == "tacos on friday"
    assert set(info[3].split(",")) == {"rooms-me", peer_name}
    h.stop()


def test_edits_reactions_and_own_messages_from_other_devices(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "msgs-me"), "msgs-peer"
    group, _ = setup_rooms(synapse, "msgs-me", peer_name)
    h = harness(me_id)
    h.ready()

    async def peer_actions(peer):
        original = await peer.send(group, "typo here")
        await peer.client.room_send(group, "m.room.message", {
            "msgtype": "m.text", "body": "* fixed here", "m.new_content": {"msgtype": "m.text", "body": "fixed here"},
            "m.relates_to": {"rel_type": "m.replace", "event_id": original}})
        await peer.client.room_send(group, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": original, "key": "\U0001f44d"}})

    run(synapse, peer_name, peer_actions)
    edit = h.wait_for(is_chat("(edit)"), "the edit")
    assert int(edit[3], 16) & SYSTEM and edit[4] == "\u270e %s (edit): fixed here" % peer_name
    reaction = h.wait_for(is_chat("reacted"), "the reaction")
    assert int(reaction[3], 16) & SYSTEM and "fixed here" in reaction[4]

    async def my_other_device(me):
        await me.send(group, "written on my phone")

    run(synapse, "msgs-me", my_other_device)
    mine = h.wait_for(is_chat("written on my phone"), "my own message")
    assert int(mine[3], 16) & SEND and int(mine[3], 16) & REMOTE_SEND
    assert mine[2] == "msgs-me"
    h.stop()


def test_a_restart_shows_what_was_missed_and_nothing_twice(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "restart-me"), "restart-peer"
    group, _ = setup_rooms(synapse, "restart-me", peer_name)

    first = harness(me_id)
    first.ready()
    say(synapse, peer_name, group, "seen before the restart")
    first.wait_for(is_chat("seen before"), "the first message")
    first.stop()

    say(synapse, peer_name, group, "sent while offline")

    second = harness(me_id)
    second.ready()
    missed = second.wait_for(is_chat("sent while offline"), "the missed message")
    assert int(missed[3], 16) & DELAYED
    say(synapse, peer_name, group, "live again")
    second.wait_for(is_chat("live again"), "the live message")
    rows = listing_rows(second)
    assert len(rows) == len(set(rows)) and ("chat", group, "Lunch club") in [r[:3] for r in rows]  # not doubled
    # The window opens with the room's recent history (earlier lines first) and nothing is shown twice.
    assert [l[4] for l in second.kind("CHAT")] == ["seen before the restart", "sent while offline", "live again"]
    assert [bool(int(l[3], 16) & DELAYED) for l in second.kind("CHAT")] == [True, True, False]
    second.stop()


def test_joining_from_the_buddy_list_opens_the_chat(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "join-me"), "join-peer"
    group, _ = setup_rooms(synapse, "join-me", peer_name)
    h = harness(me_id)
    h.ready()

    h.command("join " + group)
    joined = h.wait_for(lambda l: l[0] == "JOINED", "the chat to open")
    assert joined[1] == "Lunch club" and joined[2] == group
    h.command("info " + group)
    info = h.wait_for(lambda l: l[0] == "INFO", "info")
    assert info[2] == "tacos on friday" and set(info[3].split(",")) == {"join-me", peer_name}

    h.command("join !not-a-room:localhost")
    failed = h.wait_for(lambda l: l[0] == "JOINFAILED", "the failure")
    assert failed[1] == "!not-a-room:localhost"
    h.stop()


# -- sending ---------------------------------------------------------------------------
import time

from test_actions_synapse import receipts, timeline

ERROR = 0x200


def setup_send_rooms(synapse, me_name, peer_name):
    """Rooms for the sending tests, all created by the peer with the plugin's user joined."""

    async def peer_side(peer):
        async def me_side(me):
            rooms = {
                "group": await peer.make_room_with(me, name="Lunch club", power_level_override={"users": {me.creds.user_id: 50}}),
                "direct": await peer.make_room_with(me, is_direct=True),
                "announce": await peer.make_room_with(me, name="Announcements", power_level_override={"events_default": 50}),
            }
            me.set_direct({peer.creds.user_id: [rooms["direct"]]})
            return rooms

        return await with_user(synapse, me_name, me_side)

    return run(synapse, peer_name, peer_side)


def peer_messages(synapse, peer_name, room, sender):
    """The contents of what ``sender`` wrote in ``room``, as the peer's client sees them."""

    async def look(peer):
        return [e.source["content"] for e in await timeline(peer, room) if e.sender == sender]

    return run(synapse, peer_name, look)


def eventually(fn, predicate, what, timeout=15):
    deadline = time.monotonic() + timeout
    while True:
        value = fn()
        if predicate(value):
            return value
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for %s; last value: %r" % (what, value))
        time.sleep(0.3)


def open_chat(h, room_id):
    """What double-clicking the room in the buddy list does."""
    h.command("join " + room_id)
    h.wait_for(lambda l: l[0] == "JOINED" and l[2] == room_id, "the chat of %s to open" % room_id)


def test_messages_typed_in_pidgin_reach_the_room_once(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "out-me"), "out-peer"
    rooms = setup_send_rooms(synapse, "out-me", peer_name)
    h = harness(me_id)
    h.ready()
    open_chat(h, rooms["group"])

    h.command("chat %s hello &lt;all&gt; <b>bold</b>" % rooms["group"])
    h.command("chat %s /me waves" % rooms["group"])
    h.command("send @%s:localhost <i>psst</i> there" % peer_name)
    # What libpurple shows for what we typed: our own text, once.
    echoed = h.wait_for(is_chat("waves"), "the local echo")
    assert int(echoed[3], 16) & SEND and echoed[2] == "out-me"

    group_sent = eventually(
        lambda: peer_messages(synapse, peer_name, rooms["group"], me_id), lambda m: len(m) == 2, "both group messages")
    assert group_sent[0] == {"msgtype": "m.text", "body": "hello <all> bold", "format": "org.matrix.custom.html",
                             "formatted_body": "hello &lt;all&gt; <b>bold</b>"}
    assert (group_sent[1]["msgtype"], group_sent[1]["body"]) == ("m.emote", "waves")
    direct_sent = eventually(
        lambda: peer_messages(synapse, peer_name, rooms["direct"], me_id), lambda m: len(m) == 1, "the direct message")
    assert direct_sent[0]["formatted_body"] == "<i>psst</i> there" and direct_sent[0]["body"] == "psst there"

    # The server echoes our messages back; none of them may show up a second time.
    say(synapse, peer_name, rooms["group"], "marker")
    h.wait_for(is_chat("marker"), "the marker")
    own = [l for l in h.lines if l[0] in ("CHAT", "IM") and int(l[3], 16) & SEND]
    assert [l[4] for l in own] == ["hello &lt;all&gt; <b>bold</b>", "/me waves", "<i>psst</i> there"]
    h.stop()


def test_what_cannot_be_sent_is_reported_in_the_conversation(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "fail-me"), "fail-peer"
    rooms = setup_send_rooms(synapse, "fail-me", peer_name)
    h = harness(me_id)
    h.ready()
    open_chat(h, rooms["announce"])

    h.command("chat %s may I speak?" % rooms["announce"])
    denied = h.wait_for(lambda l: l[0] == "CHAT" and int(l[3], 16) & ERROR, "the permission error")
    assert int(denied[3], 16) & SYSTEM and denied[1] == "Announcements"
    assert "Not delivered" in denied[4] and "may I speak?" in denied[4] and "not allowed" in denied[4]

    # Nothing was sent.
    assert peer_messages(synapse, peer_name, rooms["announce"], me_id) == []
    h.stop()


def test_typing_and_read_receipts(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "seen-me"), "seen-peer"
    peer_id = "@%s:localhost" % peer_name
    rooms = setup_send_rooms(synapse, "seen-me", peer_name)
    h = harness(me_id)
    h.ready()

    # Typing in an IM goes both ways.
    h.command("send %s hi" % peer_id)
    h.command("typing %s 1" % peer_id)

    async def typing_users(peer):
        return (await peer_view_of(peer, rooms["direct"])).typing_users

    eventually(lambda: run(synapse, peer_name, typing_users), lambda u: u == [me_id], "our typing notice")
    h.command("typing %s 0" % peer_id)
    eventually(lambda: run(synapse, peer_name, typing_users), lambda u: u == [], "the typing to stop")

    async def peer_types(peer, on):
        await peer.client.room_typing(rooms["direct"], on)

    run(synapse, peer_name, lambda p: peer_types(p, True))
    assert h.wait_for(lambda l: l[0] == "TYPING", "the peer typing")[1] == peer_id
    run(synapse, peer_name, lambda p: peer_types(p, False))
    assert h.wait_for(lambda l: l[0] == "TYPINGSTOP", "the typing to stop")[1] == peer_id

    # A read receipt goes out when Pidgin reports the conversation as seen, not before.
    event_id = say(synapse, peer_name, rooms["group"], "please read")
    h.wait_for(is_chat("please read"), "the message")
    h.command("unseen %s 1" % rooms["group"])
    time.sleep(1.5)
    assert receipts_of(synapse, peer_name, rooms["group"]).get(me_id) is None
    h.command("seen %s" % rooms["group"])
    eventually(lambda: receipts_of(synapse, peer_name, rooms["group"]).get(me_id), lambda e: e == event_id, "the read receipt")
    h.stop()


def test_changing_the_topic_from_pidgin(synapse, harness):
    me_id, peer_name = ensure_user(synapse, "topic-me"), "topic-peer"
    rooms = setup_send_rooms(synapse, "topic-me", peer_name)
    h = harness(me_id)
    h.ready()
    open_chat(h, rooms["group"])

    h.command("topic %s brand new topic" % rooms["group"])
    line = h.wait_for(is_chat("changed the topic"), "the topic line")
    assert line[4] == "You changed the topic to: brand new topic" and int(line[3], 16) & SYSTEM
    h.command("info " + rooms["group"])
    assert h.wait_for(lambda l: l[0] == "INFO", "info")[2] == "brand new topic"

    open_chat(h, rooms["announce"])
    h.command("topic %s denied topic" % rooms["announce"])
    denied = h.wait_for(lambda l: l[0] == "CHAT" and int(l[3], 16) & ERROR, "the permission error")
    assert "Topic: denied topic" in denied[4] and "not allowed" in denied[4]
    h.stop()


async def peer_view_of(peer, room_id):
    await peer.client.sync(timeout=0, full_state=True)
    return peer.client.rooms[room_id]


def receipts_of(synapse, peer_name, room):
    return run(synapse, peer_name, lambda peer: receipts(peer, room))
