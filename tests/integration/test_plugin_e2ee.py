"""Encryption and session verification through the real plugin (libpurple core -> host -> Pgi -> Python -> Synapse),
with matrix-js-sdk (Element Web's engine) as the peer."""
import secrets

from test_plugin_rooms import RECV, open_chat, SYSTEM, ensure_user, harness, installed_plugin, run  # noqa: F401


def join_and_mark_direct(synapse, name, room_id, peer_id):
    """The user (as another session, with no keys) accepts the invitation and files the room as a direct one."""

    async def side(me):
        await me.client.join(room_id)
        me.set_direct({peer_id: [room_id]})

    run(synapse, name, side)


def test_an_encrypted_direct_message_works_both_ways(synapse, harness, jspeer_factory):
    me_name, peer_name = "pe-me", "pe-peer"
    ensure_user(synapse, me_name)
    peer = jspeer_factory(peer_name)
    room = peer.call("create_room", invite=["@%s:localhost" % me_name], encrypted=True, is_direct=True)["room_id"]
    join_and_mark_direct(synapse, me_name, room, peer.user_id)

    h = harness("@%s:localhost" % me_name)
    h.ready()
    peer.call("send", room_id=room, body="ciphertext on the wire")
    got = h.wait_for(lambda l: l[0] == "IM" and int(l[3], 16) & RECV and "ciphertext" in l[4], "the decrypted message")
    assert got[4] == "ciphertext on the wire"
    notice = h.wait_for(lambda l: l[0] == "IM" and int(l[3], 16) & SYSTEM and "end-to-end encrypted" in l[4], "the encryption notice")
    assert h.lines.index(notice) < h.lines.index(got)

    h.command("send %s:localhost no one else can read this" % ("@" + peer_name))
    sent = peer.wait_for(lambda e: e.get("event") == "message" and e["sender"] == "@%s:localhost" % me_name, "our message")
    assert sent["encrypted"] and sent["body"] == "no one else can read this"
    h.stop()


def test_an_encrypted_group_chat_works_both_ways(synapse, harness, jspeer_factory):
    me_name, peer_name = "pg-me", "pg-peer"
    ensure_user(synapse, me_name)
    peer = jspeer_factory(peer_name)
    room = peer.call("create_room", invite=["@%s:localhost" % me_name], encrypted=True, name="Vault")["room_id"]

    async def join(me):
        await me.client.join(room)

    run(synapse, me_name, join)

    h = harness("@%s:localhost" % me_name)
    h.ready()
    open_chat(h, room)
    h.wait_for(lambda l: l[0] == "CHAT" and int(l[3], 16) & SYSTEM and "end-to-end encrypted" in l[4], "the encryption notice")
    peer.call("send", room_id=room, body="in the vault")
    h.wait_for(lambda l: l[0] == "CHAT" and "in the vault" in l[4], "the decrypted message")
    h.command("chat %s from the client" % room)
    sent = peer.wait_for(lambda e: e.get("event") == "message" and e["sender"] == "@%s:localhost" % me_name, "our message")
    assert sent["encrypted"] and sent["body"] == "from the client"
    h.stop()


def element_and_client(synapse, harness, jspeer_factory):
    name = "pv-" + secrets.token_hex(3)
    ensure_user(synapse, name)
    element = jspeer_factory(name, device_name="Element (js)", cross_signing=True)
    h = harness("@%s:localhost" % name)
    h.ready()
    return element, h


def check_emoji_dialog_and_confirm(element, h):
    dialog = h.wait_for(lambda l: l[0] == "REQUEST" and "emoji match" in l[1], "the emoji dialog")
    assert dialog[3] == "They match|They don't match"
    theirs = element.wait_for(lambda e: e.get("event") == "sas", "the emoji of the other session")
    assert all(glyph in dialog[2] for glyph, _name in theirs["emoji"])
    h.command("answer 0")
    element.call("confirm_sas")
    done = h.wait_for(lambda l: l[0] == "NOTIFY" and "Session verified" in l[2], "the success message")
    assert done[1] == "info"
    element.wait_for(lambda e: e.get("event") == "verification_verified", "the other session to finish")


def test_we_start_the_verification_from_the_account_menu(synapse, harness, jspeer_factory):
    element, h = element_and_client(synapse, harness, jspeer_factory)
    h.command("action Verify this session")
    element.wait_for(lambda e: e.get("event") == "verification_request", "the request")
    element.call("accept_verification")
    check_emoji_dialog_and_confirm(element, h)
    h.stop()


def test_the_other_session_starts_the_verification(synapse, harness, jspeer_factory):
    element, h = element_and_client(synapse, harness, jspeer_factory)
    element.call("request_verification", device_id=h_device(synapse, element, h))
    ask = h.wait_for(lambda l: l[0] == "REQUEST" and "Verify this session" in l[1], "the request dialog")
    assert ask[3] == "Verify|Ignore" and "Element (js)" in ask[2]
    h.command("answer 0")
    check_emoji_dialog_and_confirm(element, h)
    h.stop()


def h_device(synapse, element, h):
    """The device id of the plugin's session: the other device of the account."""
    others = [d for d in synapse.devices(element.user_id) if d != element.device_id]
    assert len(others) == 1
    return others[0]


def test_a_mismatch_is_reported(synapse, harness, jspeer_factory):
    element, h = element_and_client(synapse, harness, jspeer_factory)
    h.command("action Verify this session")
    element.wait_for(lambda e: e.get("event") == "verification_request", "the request")
    element.call("accept_verification")
    h.wait_for(lambda l: l[0] == "REQUEST" and "emoji match" in l[1], "the emoji dialog")
    h.command("answer 1")
    failed = h.wait_for(lambda l: l[0] == "NOTIFY" and l[1] == "error", "the failure message")
    assert "did not match" in failed[3]
    h.stop()


def test_keys_survive_a_restart(synapse, harness, jspeer_factory):
    """The key store and its passphrase persist: the same device reads what was sent while the client was off."""
    me_name, peer_name = "pr-me", "pr-peer"
    ensure_user(synapse, me_name)
    peer = jspeer_factory(peer_name)
    room = peer.call("create_room", invite=["@%s:localhost" % me_name], encrypted=True, is_direct=True)["room_id"]
    join_and_mark_direct(synapse, me_name, room, peer.user_id)

    first = harness("@%s:localhost" % me_name)
    first.ready()
    first.stop()
    devices = synapse.devices("@%s:localhost" % me_name)

    peer.call("send", room_id=room, body="sent while you were away")
    second = harness("@%s:localhost" % me_name)
    second.ready()
    got = second.wait_for(lambda l: l[0] == "IM" and "while you were away" in l[4], "the message sent in the meantime")
    assert int(got[3], 16) & 0x400  # delayed: a catch-up line
    assert synapse.devices("@%s:localhost" % me_name) == devices
    second.stop()
