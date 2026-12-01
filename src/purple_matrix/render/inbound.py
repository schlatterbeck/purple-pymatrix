"""Matrix events -> lines for libpurple.

Works on the raw event dictionaries (``event.source`` in nio), so it does not
depend on nio's event classes and also sees decrypted events unchanged.
Wording of state events follows Element X (libraries/eventformatter).
"""
from __future__ import annotations

import dataclasses
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol

from ..matrix_backend.events import Attachment, Line
from .html import escape, plain_to_html, sanitize_html

CUSTOM_HTML = "org.matrix.custom.html"
SNIPPET_LENGTH = 80
_REPLY_FALLBACK = re.compile(r"\A(?:> ?[^\n]*\n)+\n?")
_FALLBACK_QUOTE = re.compile(r"\A> <(@[^>\s]+)> (.*)")
_MEDIA = {"m.image": "image", "m.file": "file", "m.audio": "audio", "m.video": "video"}
# (what it says about ourselves, what it says about somebody else)
_VERIFICATION = {
    "m.key.verification.request": ("You request to verify a session", "%s requests to verify a session"),
    "m.key.verification.ready": ("You are ready to verify", "%s is ready to verify"),
    "m.key.verification.cancel": ("You cancelled a verification", "%s cancelled a verification"),
    "m.key.verification.done": ("You finished a verification", "%s finished a verification"),
}


class Labels(Protocol):
    def user_label(self, user_id: str) -> str: ...


class EventCache:
    """Recent events by id, for quoting replies and describing redactions/reactions."""

    def __init__(self, size: int = 5000) -> None:
        self._size = size
        self._items: OrderedDict[str, tuple[str, str, str]] = OrderedDict()

    def put(self, event_id: str, sender: str, text: str, kind: str) -> None:
        self._items[event_id] = (sender, text, kind)
        self._items.move_to_end(event_id)
        while len(self._items) > self._size:
            self._items.popitem(last=False)

    def get(self, event_id: str) -> tuple[str, str, str] | None:
        return self._items.get(event_id)


@dataclass
class RenderContext:
    me: str
    cache: EventCache
    show_reactions: bool = True
    media: dict[str, str] = dataclasses.field(default_factory=dict)  # mxc url -> file downloaded for it


def snippet(text: str, limit: int = SNIPPET_LENGTH) -> str:
    first = text.strip().split("\n", 1)[0]
    return first if len(first) <= limit else first[: limit - 1] + "\u2026"


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "kB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            return "%d %s" % (value, unit) if unit == "B" else "%.1f %s" % (value, unit)
        value /= 1000
    return ""


def strip_reply_fallback(body: str) -> str:
    return _REPLY_FALLBACK.sub("", body, count=1)


def _body_html(content: dict, has_reply: bool) -> tuple[str, str]:
    """Return ``(html, plain)`` of a message body, without reply fallbacks."""
    body = content.get("body") if isinstance(content.get("body"), str) else ""
    plain = strip_reply_fallback(body) if has_reply else body
    formatted = content.get("formatted_body")
    if content.get("format") == CUSTOM_HTML and isinstance(formatted, str) and formatted:
        return sanitize_html(formatted), plain
    return plain_to_html(plain), plain


def _media_line(content: dict, kind: str, files: dict[str, str]) -> tuple[str, str, Attachment | None]:
    name = content.get("filename") or content.get("body") or kind
    info = content.get("info") if isinstance(content.get("info"), dict) else {}
    url = content.get("url") or (content.get("file") or {}).get("url") or ""
    size = info.get("size")
    text = "[%s] %s" % (kind, name)
    if isinstance(size, int):
        text += " (%s)" % _human_size(size)
    if url:
        text += " " + url
    html = escape(text)
    caption = content.get("body")
    if content.get("filename") and isinstance(caption, str) and caption != content["filename"]:
        html += "<br>" + plain_to_html(caption)
    attachment = None
    if url in files:
        shown = name.replace("\\", "/").rsplit("/", 1)[-1] or name  # a name, never a path
        attachment = Attachment(files[url], shown, kind == "image")
    return html, text, attachment


class _Renderer:
    def __init__(self, ev: dict, room_id: str, labels: Labels, ctx: RenderContext) -> None:
        self.ev, self.room_id, self.labels, self.ctx = ev, room_id, labels, ctx
        self.sender: str = ev["sender"]
        self.event_id: str = ev["event_id"]
        self.ts = int(ev.get("origin_server_ts") or 0)
        self.content = ev.get("content") if isinstance(ev.get("content"), dict) else {}

    # -- helpers ------------------------------------------------------------
    def label(self, user_id: str) -> str:
        return self.labels.user_label(user_id)

    def actor(self, user_id: str) -> str:
        return "You" if user_id == self.ctx.me else escape(self.label(user_id))

    def line(self, kind: str, html: str) -> Line:
        return Line(
            self.room_id, self.ts, self.event_id, kind, self.sender, self.label(self.sender), html,
            self.sender == self.ctx.me, False,
        )

    def system(self, html: str) -> Line:
        return self.line("system", html)

    def quote_of(self, event_id: str, fallback_body: str = "") -> tuple[str, str] | None:
        cached = self.ctx.cache.get(event_id)
        if cached is not None and cached[2] == "message":
            return cached[0], cached[1]
        match = _FALLBACK_QUOTE.match(fallback_body)
        return (match.group(1), match.group(2)) if match else None

    # -- message events ---------------------------------------------------------
    def message(self) -> Line | None:
        content = self.content
        if not content:  # redacted: the redaction event reports it
            return None
        relates = content.get("m.relates_to") if isinstance(content.get("m.relates_to"), dict) else {}
        if relates.get("rel_type") == "m.replace" and isinstance(relates.get("event_id"), str):
            return self.edit(relates["event_id"])

        reply_id = None
        in_reply_to = relates.get("m.in_reply_to")
        if isinstance(in_reply_to, dict) and not relates.get("is_falling_back"):
            reply_id = in_reply_to.get("event_id")
        msgtype = content.get("msgtype")
        body = content.get("body") if isinstance(content.get("body"), str) else ""

        kind = "message"
        if msgtype in ("m.text", "m.notice", "m.emote"):
            html, plain = _body_html(content, reply_id is not None)
            kind = {"m.text": "message", "m.notice": "notice", "m.emote": "emote"}[msgtype]
            if kind == "emote":
                html = "/me " + html
        elif msgtype in _MEDIA:
            html, plain, attachment = _media_line(content, _MEDIA[msgtype], self.ctx.media)
            self.ctx.cache.put(self.event_id, self.sender, plain, "message")
            return dataclasses.replace(self.line(kind, html), attachment=attachment)
        elif msgtype == "m.location":
            html, plain = escape("[location] %s %s" % (body, content.get("geo_uri", "")).strip()), body
        elif isinstance(msgtype, str) and msgtype in _VERIFICATION:
            # A verification request sent into the room (some clients do that; it is encrypted like a message).
            about_us, about_others = _VERIFICATION[msgtype]
            return self.system(about_us if self.sender == self.ctx.me else about_others % self.actor(self.sender))
        else:
            html, plain = escape("[unsupported: %s] %s" % (msgtype, body)), body

        if reply_id:
            quoted = self.quote_of(reply_id, body)
            if quoted is not None:
                html = "<i>\u21aa %s: %s</i><br>%s" % (
                    escape(self.label(quoted[0])), escape(snippet(quoted[1])), html,
                )
        self.ctx.cache.put(self.event_id, self.sender, plain, "message")
        return self.line(kind, html)

    def edit(self, target_id: str) -> Line:
        new = self.content.get("m.new_content") if isinstance(self.content.get("m.new_content"), dict) else self.content
        html, plain = _body_html(new, False)
        cached = self.ctx.cache.get(target_id)
        if cached is not None:
            self.ctx.cache.put(target_id, cached[0], plain, cached[2])
        return self.system("\u270e %s (edit): %s" % (self.actor(self.sender), html))

    def encrypted(self) -> Line | None:
        if not self.content:  # redacted (see render_event): nothing left to decrypt
            return None
        return dataclasses.replace(self.line("message", "<i>[unable to decrypt]</i>"), undecrypted=True)

    def sticker(self) -> Line:
        body = self.content.get("body") if isinstance(self.content.get("body"), str) else ""
        return self.line("message", escape("[sticker] %s" % body))

    def redaction(self) -> Line | None:
        target = self.ev.get("redacts") or self.content.get("redacts")
        cached = self.ctx.cache.get(target) if isinstance(target, str) else None
        if cached is not None and cached[2] == "reaction":
            return None  # a reaction was removed
        text = "%s deleted a message" % self.actor(self.sender)
        if cached is not None and cached[1]:
            text += ": \u201c%s\u201d" % escape(snippet(cached[1]))
        return self.system(text)

    def reaction(self) -> Line | None:
        relates = self.content.get("m.relates_to") if isinstance(self.content.get("m.relates_to"), dict) else {}
        target, key = relates.get("event_id"), relates.get("key")
        self.ctx.cache.put(self.event_id, self.sender, "", "reaction")
        if not self.ctx.show_reactions or not isinstance(key, str):
            return None
        cached = self.ctx.cache.get(target) if isinstance(target, str) else None
        what = "a message"
        if cached is not None and cached[2] == "message" and cached[1]:
            what = "\u201c%s\u201d" % escape(snippet(cached[1]))
        return self.system("%s reacted %s to %s" % (self.actor(self.sender), escape(key), what))

    # -- state events -------------------------------------------------------------
    def member(self) -> Line | None:
        content = self.content
        prev = (self.ev.get("unsigned") or {}).get("prev_content") or {}
        target = self.ev.get("state_key")
        if not isinstance(target, str):
            return None
        membership, was = content.get("membership"), prev.get("membership")
        name = content.get("displayname") or prev.get("displayname") or self.label(target)
        who = "You" if target == self.ctx.me else escape(name)
        actor = self.actor(self.sender)
        subject = "you" if target == self.ctx.me else escape(name)
        reason = content.get("reason")
        suffix = ": %s" % escape(reason) if isinstance(reason, str) and reason else ""

        if membership == "join":
            if was == "join":
                old, new = prev.get("displayname"), content.get("displayname")
                if old == new:
                    return None  # avatar change or similar
                if old and new:
                    return self.system("%s changed their display name from %s to %s" % (who, escape(old), escape(new)))
                if new:
                    return self.system("%s set their display name to %s" % (who, escape(new)))
                return self.system("%s removed their display name (it was %s)" % (who, escape(old)))
            return self.line("membership", "%s joined the room" % who)
        if membership == "leave":
            if self.sender == target:
                text = "rejected the invitation" if was == "invite" else "left the room"
                return self.line("membership", "%s %s" % (who, text))
            verb = "unbanned" if was == "ban" else "removed"
            return self.system("%s %s %s%s" % (actor, verb, subject, "" if verb == "unbanned" else suffix))
        if membership == "invite":
            return self.system("%s invited %s" % (actor, subject))
        if membership == "ban":
            return self.system("%s banned %s%s" % (actor, subject, suffix))
        return None

    def name(self) -> Line:
        name = self.content.get("name")
        if isinstance(name, str) and name:
            return self.system("%s changed the room name to: %s" % (self.actor(self.sender), escape(name)))
        return self.system("%s removed the room name" % self.actor(self.sender))

    def topic(self) -> Line:
        topic = self.content.get("topic")
        if isinstance(topic, str) and topic:
            return self.system("%s changed the topic to: %s" % (self.actor(self.sender), escape(topic)))
        return self.system("%s removed the room topic" % self.actor(self.sender))

    def encryption(self) -> Line:
        return self.system("%s turned on end-to-end encryption" % self.actor(self.sender))


def render_event(ev: dict, room_id: str, labels: Labels, ctx: RenderContext) -> Line | None:
    """Render one timeline event, or return ``None`` if it has nothing to show."""
    if not isinstance(ev.get("type"), str) or not isinstance(ev.get("sender"), str) or not isinstance(ev.get("event_id"), str):
        return None
    # A redacted event (an encrypted one too: FluffyChat and Element show "Message removed") has no content
    # left. The redaction event itself is in the timeline and reports it, with the author.
    unsigned = ev.get("unsigned")
    if isinstance(unsigned, dict) and unsigned.get("redacted_because"):
        return None
    r = _Renderer(ev, room_id, labels, ctx)
    handlers = {
        "m.room.message": r.message,
        "m.room.encrypted": r.encrypted,
        "m.sticker": r.sticker,
        "m.room.redaction": r.redaction,
        "m.reaction": r.reaction,
        "m.room.member": r.member,
        "m.room.name": r.name,
        "m.room.topic": r.topic,
        "m.room.encryption": r.encryption,
    }
    handler = handlers.get(ev["type"])
    return handler() if handler else None
