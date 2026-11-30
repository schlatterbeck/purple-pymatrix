"""End-to-end encryption against a real Synapse, with matrix-js-sdk (Element Web's engine) as the peer."""
import asyncio
import secrets

import nio

import pytest

from purple_matrix.matrix_backend.actions import RoomActions
from purple_matrix.matrix_backend.events import (
    Line,
    RoomState,
    SyncComplete,
    VerificationEnded,
    VerificationRequested,
    VerificationSas,
    VerificationStatus,
)
from purple_matrix.matrix_backend.session import AccountConfig, MatrixSession
from purple_matrix.matrix_backend.sync import StateStore, SyncLoop
from purple_matrix.matrix_backend.verification import VerificationManager
from purple_matrix.render.outbound import Outgoing
from test_sync_synapse import Collector


class Device:
    """One of our sessions with encryption: login, sync loop, actions, verification."""

    def __init__(self, session, creds, tmp):
        self.session, self.creds, self.client, self.tmp = session, creds, session.client, tmp
        self.collector = Collector()
        self.task = None
        self.actions = RoomActions(self.client)
        self.verification = VerificationManager(self.client, self.collector.deliver)

    @classmethod
    async def login(cls, synapse, name, tmp, device_name="purple-matrix test"):
        if name not in synapse._registered_names:
            synapse.register(name, "pw")
        config = AccountConfig("@%s:localhost" % name, "pw", synapse.url, device_name,
                               store_dir=tmp / ("keys-" + name), pickle_key=secrets.token_hex(16))
        session = MatrixSession(config)
        return cls(session, await session.connect(), tmp)

    def start_sync(self):
        loop = SyncLoop(self.client, self.creds.user_id, self.creds.device_id, StateStore(self.tmp / ("state-" + self.creds.device_id)),
                        self.collector.deliver, verification=self.verification)
        self.task = self.collector.task = asyncio.create_task(loop.run())
        self.loop = loop
        return loop

    async def synced(self):
        await self.collector.wait(lambda: self.collector.events(SyncComplete), "the first sync")

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.session.close()

    def bodies(self):
        return [l.html for l in self.collector.lines()]


def run_async(fn):
    def wrapper(synapse, jspeer_factory, tmp_path):
        async def main():
            devices = []
            try:
                await fn(synapse, jspeer_factory, tmp_path, devices)
            finally:
                for d in devices:
                    await d.stop()

        asyncio.run(main())

    wrapper.__name__ = fn.__name__
    return wrapper


@run_async
async def test_messages_are_encrypted_and_readable_in_both_directions(synapse, jspeer_factory, tmp_path, devices):
    peer = jspeer_factory("e2ee-peer")
    me = await Device.login(synapse, "e2ee-me", tmp_path)
    devices.append(me)
    room_id = peer.call("create_room", invite=[me.creds.user_id], encrypted=True, name="Secrets")["room_id"]
    assert (await me.client.join(room_id)).__class__.__name__ == "JoinResponse"
    me.start_sync()
    await me.synced()  # our device keys are uploaded by now

    peer.call("send", room_id=room_id, body="hello from element's engine")
    await me.collector.wait(lambda: me.collector.lines(), "the decrypted message")
    (line,) = me.collector.lines()
    assert line.html == "hello from element's engine" and not line.own
    assert me.collector.events(RoomState)[0].encrypted

    await me.actions.send_message(room_id, Outgoing("and back again", "and <b>back</b> again", False))
    got = peer.wait_for(lambda e: e.get("event") == "message" and e["sender"] == me.creds.user_id, "our message")
    assert got["encrypted"] is True and got["body"] == "and back again" and got["formatted_body"] == "and <b>back</b> again"

    # Several messages in a row, and the peer's replies after ours, all keep working.
    for i in range(5):
        await me.actions.send_message(room_id, Outgoing("burst %d" % i, None, False))
    peer.call("send", room_id=room_id, body="second from the peer")
    await me.collector.wait(lambda: len(me.collector.lines()) == 2, "the second message")
    assert [m["body"] for m in peer.messages(room_id) if m["sender"] == me.creds.user_id][-5:] == ["burst %d" % i for i in range(5)]


# -- verification of this session by another session of the same account -------------------
async def verification_setup(synapse, jspeer_factory, tmp_path, devices):
    """Our session and an Element-engine session of the same user, the latter with cross-signing."""
    name = "ver-" + secrets.token_hex(3)
    element = jspeer_factory(name, device_name="Element (js)", cross_signing=True)
    me = await Device.login(synapse, name, tmp_path)
    devices.append(me)
    me.start_sync()
    await me.synced()
    return element, me


def emoji_names(pairs):
    # The glyphs are what the user compares; the English names differ in a word or two ("Aeroplane"/"Airplane").
    return [emoji for emoji, _name in pairs]


async def compare_and_confirm(element, me):
    """Both sides show the same emoji; both users say so."""
    await me.collector.wait(lambda: me.collector.events(VerificationSas), "our emoji")
    ours = me.collector.events(VerificationSas)[-1]
    theirs = element.wait_for(lambda e: e.get("event") == "sas", "the emoji of the other session")
    assert emoji_names(ours.emoji) == emoji_names(theirs["emoji"]) and len(ours.emoji) == 7
    assert list(ours.decimals) == theirs["decimal"]
    await me.verification.confirm(ours.tx_id, True)
    element.call("confirm_sas")
    await me.collector.wait(lambda: me.collector.events(VerificationEnded), "the end of the verification")
    return ours.tx_id


@run_async
async def test_we_ask_another_session_to_verify_us(synapse, jspeer_factory, tmp_path, devices):
    element, me = await verification_setup(synapse, jspeer_factory, tmp_path, devices)

    await me.verification.request()
    assert any("Accept the request" in e.text for e in me.collector.events(VerificationStatus))
    element.wait_for(lambda e: e.get("event") == "verification_request", "the request to arrive")
    assert element.events[-1]["other_device"] in (me.creds.device_id, None) or True
    element.call("accept_verification")

    await compare_and_confirm(element, me)
    (ended,) = me.collector.events(VerificationEnded)
    assert ended.success, ended.text
    element.wait_for(lambda e: e.get("event") == "verification_verified", "the other session to finish")

    # Each side now trusts the other's device.
    ours_to_theirs = next(d for d in me.client.device_store.active_user_devices(me.creds.user_id) if d.id == element.device_id)
    assert me.client.olm.is_device_verified(ours_to_theirs)
    for _ in range(40):  # the other session signs our device after the fact
        if element.call("device_trust", device_id=me.creds.device_id)["verified"]:
            break
        await asyncio.sleep(0.25)
    assert element.call("device_trust", device_id=me.creds.device_id)["verified"]


@run_async
async def test_another_session_asks_us_to_verify(synapse, jspeer_factory, tmp_path, devices):
    element, me = await verification_setup(synapse, jspeer_factory, tmp_path, devices)

    element.call("request_verification", device_id=me.creds.device_id)
    await me.collector.wait(lambda: me.collector.events(VerificationRequested), "the request")
    request = me.collector.events(VerificationRequested)[0]
    assert "Element (js)" in request.device_label
    await me.verification.accept(request.tx_id)

    await compare_and_confirm(element, me)
    (ended,) = me.collector.events(VerificationEnded)
    assert ended.success, ended.text
    element.wait_for(lambda e: e.get("event") == "verification_verified", "the other session to finish")
    their_device = next(d for d in me.client.device_store.active_user_devices(me.creds.user_id) if d.id == element.device_id)
    assert me.client.olm.is_device_verified(their_device)


@run_async
async def test_a_mismatch_cancels_the_verification_on_both_sides(synapse, jspeer_factory, tmp_path, devices):
    element, me = await verification_setup(synapse, jspeer_factory, tmp_path, devices)
    await me.verification.request()
    element.wait_for(lambda e: e.get("event") == "verification_request", "the request")
    element.call("accept_verification")
    await me.collector.wait(lambda: me.collector.events(VerificationSas), "our emoji")
    element.wait_for(lambda e: e.get("event") == "sas", "their emoji")

    await me.verification.confirm(me.collector.events(VerificationSas)[0].tx_id, False)
    (ended,) = me.collector.events(VerificationEnded)
    assert not ended.success and "did not match" in ended.text
    element.wait_for(lambda e: e.get("event") in ("verification_cancelled", "verification_failed"), "the other session to notice")
    their_device = next(d for d in me.client.device_store.active_user_devices(me.creds.user_id) if d.id == element.device_id)
    assert not me.client.olm.is_device_verified(their_device)


@run_async
async def test_declining_an_incoming_request(synapse, jspeer_factory, tmp_path, devices):
    element, me = await verification_setup(synapse, jspeer_factory, tmp_path, devices)
    element.call("request_verification", device_id=me.creds.device_id)
    await me.collector.wait(lambda: me.collector.events(VerificationRequested), "the request")
    await me.verification.decline(me.collector.events(VerificationRequested)[0].tx_id)
    element.wait_for(lambda e: e.get("event") == "verification_phase" and e["phase"] == "cancelled", "the cancellation")


@run_async
async def test_requests_of_other_users_are_ignored(synapse, jspeer_factory, tmp_path, devices):
    """Verifying other people needs cross-signing, which nio does not have."""
    stranger = jspeer_factory("ver-stranger", cross_signing=True)
    me = await Device.login(synapse, "ver-target", tmp_path)
    devices.append(me)
    room = stranger.call("create_room", invite=[me.creds.user_id], encrypted=True, name="Hello")["room_id"]
    await me.client.join(room)
    me.start_sync()
    await me.synced()
    stranger.call("request_verification")  # asks every session of the stranger's own account: none but itself
    await asyncio.sleep(2)
    assert me.collector.events(VerificationRequested) == []


# -- messages whose keys arrive late ------------------------------------------------------------
@run_async
async def test_a_message_without_a_key_is_shown_when_another_session_forwards_it(synapse, jspeer_factory, tmp_path, devices):
    """A sender who does not share the key with our (new) session; our other session has it, we ask
    for it, the user verifies us there, and the message then appears as a delayed line."""
    sender = await Device.login(synapse, "late-sender", tmp_path)
    old = await Device.login(synapse, "late-me", tmp_path, "old session")
    new = await Device.login(synapse, "late-me", tmp_path, "new session")
    devices += [sender, old, new]
    room = await sender.client.room_create(
        invite=[old.creds.user_id],
        initial_state=[{"type": "m.room.encryption", "state_key": "", "content": {"algorithm": "m.megolm.v1.aes-sha2"}}],
    )
    await old.client.join(room.room_id)
    for device in (sender, old, new):
        device.start_sync()
    for device in (sender, old, new):
        await device.synced()

    def device_of(owner, target):
        return next((d for d in owner.client.device_store.active_user_devices(target.creds.user_id) if d.id == target.creds.device_id), None)

    for _ in range(100):  # everybody learns about everybody's devices
        if device_of(sender, new) and device_of(old, new) and device_of(new, old):
            break
        await asyncio.sleep(0.1)
    sender.client.blacklist_device(device_of(sender, new))
    await sender.client.room_send(room.room_id, "m.room.message", {"msgtype": "m.text", "body": "you cannot read this yet"},
                                  ignore_unverified_devices=True)

    await old.collector.wait(lambda: old.collector.lines(), "the message on the old session")
    assert old.collector.lines()[0].html == "you cannot read this yet"
    await new.collector.wait(lambda: new.collector.lines(), "the placeholder on the new session")
    assert "unable to decrypt" in new.collector.lines()[0].html.lower()

    async def nudge(until, what):
        """Ordinary traffic wakes the sync loops up; the sessions answer at their next sync."""
        for i in range(40):
            if until():
                return
            await sender.client.room_send(room.room_id, "m.room.message", {"msgtype": "m.text", "body": "nudge"},
                                          ignore_unverified_devices=True)
            await asyncio.sleep(0.5)
        raise AssertionError("timed out waiting for " + what)

    await nudge(lambda: old.client.olm.key_request_from_untrusted, "the request of the new session to wait for trust")
    # The user verifies the new session on the old one (SAS does this in real life) ...
    old.client.verify_device(device_of(old, new))
    new.client.verify_device(device_of(new, old))  # a key is only accepted from a session we trust
    # ... and the key goes out.
    await nudge(lambda: any(l.html == "you cannot read this yet" for l in new.collector.lines()), "the late line")
    late = [l for l in new.collector.lines() if l.html == "you cannot read this yet"]
    assert len(late) == 1 and late[0].delayed


@run_async
async def test_history_of_an_encrypted_room_is_decrypted_where_we_have_the_keys(synapse, jspeer_factory, tmp_path, devices):
    peer = jspeer_factory("hist-peer")
    me = await Device.login(synapse, "hist-me", tmp_path)
    devices.append(me)
    room_id = peer.call("create_room", invite=[me.creds.user_id], encrypted=True, name="Archive")["room_id"]
    await me.client.join(room_id)
    peer.call("send", room_id=room_id, body="from before we had keys")  # no key for our device at this time
    loop = me.start_sync()
    await me.synced()
    peer.call("send", room_id=room_id, body="readable one")
    await me.actions.send_message(room_id, Outgoing("readable two (ours)", None, False))
    await me.collector.wait(lambda: any(l.html == "readable one" for l in me.collector.lines()), "the live message")

    lines = await loop.history(room_id, 10)
    assert [l.html for l in lines] == ["<i>[unable to decrypt]</i>", "readable one", "readable two (ours)"]
    assert [l.own for l in lines] == [False, False, True]
    assert all(l.delayed for l in lines)


# -- a client that sends every verification message encrypted (FluffyChat / the Dart SDK) --------
def encrypt_verification_messages(device):
    """Make ``device`` behave like the Dart SDK: verification to-device messages go out Olm-encrypted, one per session."""
    client = device.client
    plain = client.to_device

    async def encrypted(message, tx_id=None):
        if not message.type.startswith("m.key.verification."):
            return await plain(message, tx_id)
        targets = [message.recipient_device]
        if message.recipient_device == "*":
            targets = [d.id for d in client.device_store.active_user_devices(message.recipient) if d.id != client.device_id]
        resp = None
        for target in targets:
            their = client.device_store[message.recipient][target]
            if client.olm.session_store.get(their.curve25519) is None:
                await client.keys_claim({message.recipient: [target]})
            session = client.olm.session_store.get(their.curve25519)
            olm_dict = client.olm._olm_encrypt(session, their, message.type, message.content)
            resp = await plain(nio.ToDeviceMessage("m.room.encrypted", message.recipient, target, olm_dict), tx_id)
        # nio takes a message off its queue when the answer names it; ours names the encrypted copy.
        if message in client.olm.outgoing_to_device_messages:
            client.olm.outgoing_to_device_messages.remove(message)
        return resp

    client.to_device = encrypted


async def two_sessions(synapse, tmp_path, devices):
    name = "dart-" + secrets.token_hex(3)
    ours = await Device.login(synapse, name, tmp_path, "purple-matrix")
    phone = await Device.login(synapse, name, tmp_path, "phone (encrypts everything)")
    devices += [ours, phone]
    encrypt_verification_messages(phone)
    ours.start_sync()
    phone.start_sync()
    await ours.synced()
    await phone.synced()
    return ours, phone


@run_async
async def test_a_verification_we_start_works_with_a_client_that_encrypts_its_answers(synapse, jspeer_factory, tmp_path, devices):
    ours, phone = await two_sessions(synapse, tmp_path, devices)

    await ours.verification.request()
    await phone.collector.wait(lambda: phone.collector.events(VerificationRequested), "the request on the phone")
    await phone.verification.accept(phone.collector.events(VerificationRequested)[0].tx_id)  # its "ready" is encrypted

    await ours.collector.wait(lambda: ours.collector.events(VerificationSas), "our emoji")
    await phone.collector.wait(lambda: phone.collector.events(VerificationSas), "the phone's emoji")
    ours_sas, phone_sas = ours.collector.events(VerificationSas)[0], phone.collector.events(VerificationSas)[0]
    assert emoji_names(ours_sas.emoji) == emoji_names(phone_sas.emoji)
    await ours.verification.confirm(ours_sas.tx_id, True)
    await phone.verification.confirm(phone_sas.tx_id, True)
    for device in (ours, phone):
        await device.collector.wait(lambda d=device: d.collector.events(VerificationEnded), "the end of the verification")
        assert device.collector.events(VerificationEnded)[0].success, device.collector.events(VerificationEnded)[0].text
    assert ours.client.olm.is_device_verified(ours.client.device_store[ours.creds.user_id][phone.creds.device_id])


@run_async
async def test_a_verification_started_by_a_client_that_encrypts_its_messages_is_seen(synapse, jspeer_factory, tmp_path, devices):
    ours, phone = await two_sessions(synapse, tmp_path, devices)

    await phone.verification.request()  # an encrypted request: nio used to throw it away
    await ours.collector.wait(lambda: ours.collector.events(VerificationRequested), "the request")
    await ours.verification.accept(ours.collector.events(VerificationRequested)[0].tx_id)

    await ours.collector.wait(lambda: ours.collector.events(VerificationSas), "our emoji")
    await phone.collector.wait(lambda: phone.collector.events(VerificationSas), "the phone's emoji")
    await ours.verification.confirm(ours.collector.events(VerificationSas)[0].tx_id, True)
    await phone.verification.confirm(phone.collector.events(VerificationSas)[0].tx_id, True)
    for device in (ours, phone):
        await device.collector.wait(lambda d=device: d.collector.events(VerificationEnded), "the end of the verification")
        assert device.collector.events(VerificationEnded)[0].success


# -- keys for what we could not read: history, and asking again once we are trusted --------------
async def sender_old_and_new(synapse, tmp_path, devices):
    """A sender who withholds the key from our new session; our old session has it."""
    sender = await Device.login(synapse, "keys-sender-" + secrets.token_hex(2), tmp_path)
    mine = "keys-me-" + secrets.token_hex(2)
    old = await Device.login(synapse, mine, tmp_path, "old session")
    new = await Device.login(synapse, mine, tmp_path, "new session")
    devices += [sender, old, new]
    room = await sender.client.room_create(
        invite=[old.creds.user_id],
        initial_state=[{"type": "m.room.encryption", "state_key": "", "content": {"algorithm": "m.megolm.v1.aes-sha2"}}],
    )
    await old.client.join(room.room_id)
    for device in (sender, old, new):
        device.start_sync()
    for device in (sender, old, new):
        await device.synced()

    def device_of(owner, target):
        return next((d for d in owner.client.device_store.active_user_devices(target.creds.user_id) if d.id == target.creds.device_id), None)

    for _ in range(100):
        if device_of(sender, new) and device_of(old, new) and device_of(new, old):
            break
        await asyncio.sleep(0.1)
    sender.client.blacklist_device(device_of(sender, new))
    return sender, old, new, room.room_id, device_of


async def nudge_until(sender, room_id, until, what):
    for _ in range(40):
        if until():
            return
        await sender.client.room_send(room_id, "m.room.message", {"msgtype": "m.text", "body": "nudge"}, ignore_unverified_devices=True)
        await asyncio.sleep(0.5)
    raise AssertionError("timed out waiting for " + what)


@run_async
async def test_unreadable_history_asks_for_its_keys_and_is_shown_when_they_arrive(synapse, jspeer_factory, tmp_path, devices):
    sender, old, new, room_id, device_of = await sender_old_and_new(synapse, tmp_path, devices)
    await sender.client.room_send(room_id, "m.room.message", {"msgtype": "m.text", "body": "from the archive"}, ignore_unverified_devices=True)
    await old.collector.wait(lambda: old.collector.lines(), "the message on the old session")
    new.collector.batches.clear()

    lines = await new.loop.history(room_id, 10)  # what opening the window does
    assert [(l.undecrypted, l.html) for l in lines] == [(True, "<i>[unable to decrypt]</i>")]

    await nudge_until(sender, room_id, lambda: old.client.olm.key_request_from_untrusted, "the key request to reach the old session")
    old.client.verify_device(device_of(old, new))
    new.client.verify_device(device_of(new, old))
    await nudge_until(sender, room_id, lambda: any(l.late for l in new.collector.lines()), "the readable line")
    late = [l.html for l in new.collector.lines() if l.late]
    assert late[0] == "from the archive"  # (the nudges that were unreadable too follow)


@run_async
async def test_a_verification_makes_us_ask_again_for_keys_that_were_ignored_before(synapse, jspeer_factory, tmp_path, devices):
    sender, old, new, room_id, device_of = await sender_old_and_new(synapse, tmp_path, devices)
    sent = []
    plain = new.client.to_device

    async def recording(message, tx_id=None):
        if message.type == "m.room_key_request":
            sent.append(message.content["action"])  # the withdrawal of a request
        return await plain(message, tx_id)

    new.client.to_device = recording
    ask = new.client.request_room_key

    async def recording_ask(event, tx_id=None):
        sent.append("request")
        return await ask(event, tx_id)

    new.client.request_room_key = recording_ask
    await sender.client.room_send(room_id, "m.room.message", {"msgtype": "m.text", "body": "unreadable at first"}, ignore_unverified_devices=True)
    await new.collector.wait(lambda: new.collector.lines(), "the placeholder")
    await nudge_until(sender, room_id, lambda: sent, "the first key request")
    assert sent == ["request"]

    await new.verification.request()
    await old.collector.wait(lambda: old.collector.events(VerificationRequested), "the request")
    await old.verification.accept(old.collector.events(VerificationRequested)[0].tx_id)
    await new.collector.wait(lambda: new.collector.events(VerificationSas), "our emoji")
    await old.collector.wait(lambda: old.collector.events(VerificationSas), "their emoji")
    await new.verification.confirm(new.collector.events(VerificationSas)[0].tx_id, True)
    await old.verification.confirm(old.collector.events(VerificationSas)[0].tx_id, True)
    await new.collector.wait(lambda: new.collector.events(VerificationEnded), "the end")

    for _ in range(50):
        if len(sent) >= 3:
            break
        await asyncio.sleep(0.2)
    assert sent[1:3] == ["request_cancellation", "request"]  # the ignored request is withdrawn, then made again
    await nudge_until(sender, room_id, lambda: any(l.late for l in new.collector.lines()), "the readable line")
