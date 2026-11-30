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

    def __init__(self, profile, synapse, user_id):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        self.process = subprocess.Popen(
            [str(HARNESS), str(profile), synapse.url, user_id, "pw", "listen"],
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

    def start(user_id):
        h = Harness(tmp_path, synapse, user_id)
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
    assert [l[4] for l in second.kind("CHAT")] == ["sent while offline", "live again"]  # no repeat of the first one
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
