import pytest

from purple_matrix.render.inbound import EventCache, RenderContext, render_event, snippet

ME = "@me:hs"
ALICE = "@alice:hs"
BOB = "@bob:hs"
NAMES = {ME: "Me", ALICE: "Alice", BOB: "Bob"}
ROOM = "!room:hs"


class Labels:
    def user_label(self, user_id):
        return NAMES.get(user_id, user_id)


def event(etype, content, sender=ALICE, event_id="$e1", **extra):
    return {"type": etype, "sender": sender, "event_id": event_id, "origin_server_ts": 1_700_000_000_000,
            "content": content, **extra}


def message(body, sender=ALICE, event_id="$e1", **content):
    return event("m.room.message", {"msgtype": "m.text", "body": body, **content}, sender, event_id)


@pytest.fixture
def ctx():
    return RenderContext(me=ME, cache=EventCache())


def render(ev, ctx):
    return render_event(ev, ROOM, Labels(), ctx)


# -- messages -------------------------------------------------------------------
def test_plain_text_is_escaped(ctx):
    line = render(message("1 < 2 & 3\nnext"), ctx)
    assert (line.kind, line.html, line.sender_label, line.own) == ("message", "1 &lt; 2 &amp; 3<br>next", "Alice", False)
    assert (line.room_id, line.event_id, line.ts_ms) == (ROOM, "$e1", 1_700_000_000_000)


def test_formatted_body_is_sanitised(ctx):
    line = render(message("hi", format="org.matrix.custom.html", formatted_body="<b>hi</b><script>x</script>"), ctx)
    assert line.html == "<b>hi</b>"


def test_own_messages_are_flagged(ctx):
    assert render(message("mine", sender=ME), ctx).own is True


def test_emote_and_notice(ctx):
    emote = render(event("m.room.message", {"msgtype": "m.emote", "body": "waves"}), ctx)
    notice = render(event("m.room.message", {"msgtype": "m.notice", "body": "bot says"}, event_id="$e2"), ctx)
    assert (emote.kind, emote.html) == ("emote", "/me waves")
    assert (notice.kind, notice.html) == ("notice", "bot says")


def test_redacted_and_malformed_events_show_nothing(ctx):
    assert render(event("m.room.message", {}), ctx) is None
    assert render({"type": "m.room.message", "content": {"body": "x"}}, ctx) is None  # no sender/id
    assert render(event("m.some.custom.event", {"a": 1}), ctx) is None


def test_encrypted_event_is_reported(ctx):
    assert "unable to decrypt" in render(event("m.room.encrypted", {"algorithm": "m.megolm.v1.aes-sha2"}), ctx).html


# -- replies ----------------------------------------------------------------------
def test_reply_to_a_known_message_quotes_it_and_drops_the_fallback(ctx):
    render(message("the original question\nsecond line", sender=BOB, event_id="$orig"), ctx)
    reply = message(
        "> <@bob:hs> the original question\n> second line\n\nmy answer", event_id="$r",
        **{"m.relates_to": {"m.in_reply_to": {"event_id": "$orig"}}},
    )
    assert render(reply, ctx).html == "<i>\u21aa Bob: the original question</i><br>my answer"


def test_reply_to_an_unknown_message_quotes_from_the_fallback(ctx):
    reply = message(
        "> <@bob:hs> something old\n\nanswer", **{"m.relates_to": {"m.in_reply_to": {"event_id": "$gone"}}}
    )
    assert render(reply, ctx).html == "<i>\u21aa Bob: something old</i><br>answer"


def test_reply_without_any_trace_of_the_original_is_just_the_text(ctx):
    reply = message("answer", **{"m.relates_to": {"m.in_reply_to": {"event_id": "$gone"}}})
    assert render(reply, ctx).html == "answer"


def test_thread_fallback_is_not_a_quote(ctx):
    render(message("root", event_id="$root"), ctx)
    in_thread = message("in thread", event_id="$t", **{"m.relates_to": {
        "rel_type": "m.thread", "event_id": "$root", "is_falling_back": True,
        "m.in_reply_to": {"event_id": "$root"}}})
    assert render(in_thread, ctx).html == "in thread"


def test_long_quotes_are_truncated():
    assert snippet("x" * 200) == "x" * 79 + "\u2026"
    assert snippet("first\nsecond") == "first"


# -- edits, redactions, reactions --------------------------------------------------
def test_edit_is_a_new_system_line_with_the_new_text(ctx):
    render(message("old", event_id="$orig"), ctx)
    edit = event("m.room.message", {
        "msgtype": "m.text", "body": "* new", "m.new_content": {"msgtype": "m.text", "body": "new <text>"},
        "m.relates_to": {"rel_type": "m.replace", "event_id": "$orig"}}, event_id="$edit")
    line = render(edit, ctx)
    assert (line.kind, line.html) == ("system", "\u270e Alice (edit): new &lt;text&gt;")
    assert ctx.cache.get("$orig")[1] == "new <text>"  # later quotes show the edited text


def test_redaction_quotes_the_deleted_message(ctx):
    render(message("secret plan", event_id="$orig"), ctx)
    line = render(event("m.room.redaction", {}, sender=BOB, event_id="$red", redacts="$orig"), ctx)
    assert line.html == "Bob deleted a message: \u201csecret plan\u201d"


def test_redaction_of_an_unseen_message_is_still_reported(ctx):
    line = render(event("m.room.redaction", {"redacts": "$old"}, sender=ME, event_id="$red"), ctx)
    assert line.html == "You deleted a message"


def test_removing_a_reaction_is_not_reported_as_a_deleted_message(ctx):
    render(event("m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$m", "key": "\U0001f44d"}},
                 event_id="$react"), ctx)
    assert render(event("m.room.redaction", {}, event_id="$red", redacts="$react"), ctx) is None


def test_reaction_line_names_the_message(ctx):
    render(message("lunch at noon?", event_id="$m"), ctx)
    reaction = event("m.reaction", {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$m", "key": "\U0001f44d"}},
                     sender=BOB, event_id="$react")
    assert render(reaction, ctx).html == "Bob reacted \U0001f44d to \u201clunch at noon?\u201d"


def test_reactions_can_be_switched_off():
    ctx = RenderContext(ME, EventCache(), show_reactions=False)
    reaction = event("m.reaction", {"m.relates_to": {"event_id": "$m", "key": "+"}}, event_id="$r")
    assert render_event(reaction, ROOM, Labels(), ctx) is None
    assert ctx.cache.get("$r")[2] == "reaction"  # still remembered for redactions


# -- media and other message types -------------------------------------------------
def test_image_becomes_a_text_line_with_name_size_and_link(ctx):
    line = render(event("m.room.message", {"msgtype": "m.image", "body": "cat.png", "url": "mxc://hs/abc",
                                           "info": {"size": 4_200_000}}), ctx)
    assert line.html == "[image] cat.png (4.2 MB) mxc://hs/abc"


def test_media_caption_follows_the_placeholder(ctx):
    line = render(event("m.room.message", {"msgtype": "m.file", "body": "look at this", "filename": "report.pdf",
                                           "url": "mxc://hs/f", "info": {"size": 900}}), ctx)
    assert line.html == "[file] report.pdf (900 B) mxc://hs/f<br>look at this"


def test_unsupported_types_keep_their_fallback_text(ctx):
    line = render(event("m.room.message", {"msgtype": "org.example.poll", "body": "Poll: lunch?"}), ctx)
    assert line.html == "[unsupported: org.example.poll] Poll: lunch?"
    assert render(event("m.sticker", {"body": "waving"}, event_id="$s"), ctx).html == "[sticker] waving"


# -- state events ------------------------------------------------------------------
def member(membership, target, sender=None, prev=None, **content):
    ev = event("m.room.member", {"membership": membership, **content}, sender=sender or target, event_id="$m-" + membership,
               state_key=target)
    if prev is not None:
        ev["unsigned"] = {"prev_content": prev}
    return ev


@pytest.mark.parametrize(
    "ev, kind, text",
    [
        (member("join", BOB, displayname="Bob"), "membership", "Bob joined the room"),
        (member("join", ME, displayname="Me"), "membership", "You joined the room"),
        (member("leave", BOB, prev={"membership": "join", "displayname": "Bob"}), "membership", "Bob left the room"),
        (member("leave", BOB, prev={"membership": "invite"}), "membership", "Bob rejected the invitation"),
        (member("leave", BOB, sender=ALICE, prev={"membership": "join"}, reason="spam"), "system", "Alice removed Bob: spam"),
        (member("leave", BOB, sender=ALICE, prev={"membership": "ban"}), "system", "Alice unbanned Bob"),
        (member("ban", BOB, sender=ALICE, reason="rude"), "system", "Alice banned Bob: rude"),
        (member("invite", BOB, sender=ALICE), "system", "Alice invited Bob"),
        (member("invite", ME, sender=ALICE), "system", "Alice invited you"),
        (member("join", BOB, prev={"membership": "join", "displayname": "Rob"}, displayname="Bob"), "system",
         "Bob changed their display name from Rob to Bob"),
        (member("join", BOB, prev={"membership": "join"}, displayname="Bob"), "system", "Bob set their display name to Bob"),
    ],
)
def test_membership_wording_follows_element(ev, kind, text, ctx):
    line = render(ev, ctx)
    assert (line.kind, line.html) == (kind, text)


def test_membership_changes_without_visible_effect_are_skipped(ctx):
    avatar_only = member("join", BOB, prev={"membership": "join", "displayname": "Bob"}, displayname="Bob", avatar_url="mxc://x/y")
    assert render(avatar_only, ctx) is None


def test_room_name_topic_and_encryption(ctx):
    assert render(event("m.room.name", {"name": "Lunch <club>"}, state_key=""), ctx).html == "Alice changed the room name to: Lunch &lt;club&gt;"
    assert render(event("m.room.name", {}, state_key="", event_id="$n2"), ctx).html == "Alice removed the room name"
    assert render(event("m.room.topic", {"topic": "tacos"}, sender=ME, state_key="", event_id="$t"), ctx).html == "You changed the topic to: tacos"
    assert render(event("m.room.topic", {"topic": ""}, state_key="", event_id="$t2"), ctx).html == "Alice removed the room topic"
    assert render(event("m.room.encryption", {"algorithm": "m.megolm.v1.aes-sha2"}, state_key="", event_id="$x"), ctx).html == "Alice turned on end-to-end encryption"


def test_user_supplied_names_are_escaped_in_system_lines(ctx):
    line = render(member("join", BOB, displayname="<b>Bob</b>"), ctx)
    assert line.html == "&lt;b&gt;Bob&lt;/b&gt; joined the room"


# -- redacted events -------------------------------------------------------------
def test_a_redacted_encrypted_message_is_not_reported_as_undecryptable(ctx):
    redacted = event("m.room.encrypted", {}, unsigned={
        "redacted_because": {"type": "m.room.redaction", "sender": ALICE, "content": {}}})
    assert render(redacted, ctx) is None
    assert render(event("m.room.encrypted", {}), ctx) is None  # nothing to decrypt either way

    encrypted = event("m.room.encrypted", {"algorithm": "m.megolm.v1.aes-sha2", "ciphertext": "x",
                                           "sender_key": "k", "session_id": "s", "device_id": "D"})
    line = render(encrypted, ctx)
    assert line.undecrypted and line.html == "<i>[unable to decrypt]</i>"


def test_a_verification_request_sent_into_the_room_reads_as_a_request(ctx):
    line = render(message("Attempting verification request.", msgtype="m.key.verification.request"), ctx)
    assert (line.kind, line.html) == ("system", "Alice requests to verify a session")
    ours = render(message("Attempting verification request.", sender=ME, msgtype="m.key.verification.request"), ctx)
    assert ours.html == "You request to verify a session"
    ready = render(message("ready", sender=ME, msgtype="m.key.verification.ready"), ctx)
    assert ready.html == "You are ready to verify"
    other_ready = render(message("ready", msgtype="m.key.verification.ready"), ctx)
    assert other_ready.html == "Alice is ready to verify"


# -- attachments -------------------------------------------------------------------
def test_a_downloaded_image_is_an_attachment_and_an_unknown_one_stays_a_link(ctx):
    mxc = "mxc://hs/abc"
    content = {"msgtype": "m.image", "body": "cat.png", "filename": "cat.png", "url": mxc,
               "info": {"size": 1234, "mimetype": "image/png"}}
    line = render(event("m.room.message", content), ctx)
    assert line.attachment is None and mxc in line.html

    ctx.media[mxc] = "/home/me/.purple/matrix/x/media/abc-cat.png"
    line = render(event("m.room.message", content), ctx)
    assert line.attachment is not None
    assert (line.attachment.path, line.attachment.name, line.attachment.is_image) == (
        "/home/me/.purple/matrix/x/media/abc-cat.png", "cat.png", True)

    notes = event("m.room.message", {"msgtype": "m.file", "body": "notes.txt", "filename": "sub/notes.txt",
                                     "url": "mxc://hs/def", "info": {"mimetype": "text/plain"}})
    ctx.media["mxc://hs/def"] = "/tmp/notes.txt"
    line = render(notes, ctx)
    assert line.attachment.is_image is False and line.attachment.name == "notes.txt"  # a name, not a path
