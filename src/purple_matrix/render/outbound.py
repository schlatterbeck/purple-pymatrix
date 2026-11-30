"""libpurple's outgoing HTML -> Matrix message content (``body`` and optional ``formatted_body``)."""
from __future__ import annotations

import html as _html
from dataclasses import dataclass
from html.parser import HTMLParser

_STYLE = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "s": "del", "strike": "del", "del": "del"}
_DROP = {"script", "style"}
_SAFE_SCHEMES = ("http:", "https:", "mailto:", "matrix:")
_EMOTE = "/me "


@dataclass(frozen=True)
class Outgoing:
    body: str  # plain text, always present
    formatted_body: str | None  # org.matrix.custom.html, only when the text has formatting or links
    emote: bool  # "/me ..." -> m.emote


class _Converter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.plain: list[str] = []
        self.rich: list[str] = []
        self.styled = False
        self._drop = 0
        self._links: list[tuple[str | None, int]] = []  # (href if kept else None, plain length at start)
        self._open: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _DROP:
            self._drop += 1
        elif self._drop:
            return
        elif tag in _STYLE:
            self.rich.append("<%s>" % _STYLE[tag])
            self._open.append(tag)
            self.styled = True
        elif tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            keep = href if href.lower().startswith(_SAFE_SCHEMES) else None
            if keep:
                self.rich.append('<a href="%s">' % _html.escape(keep, quote=True))
                self.styled = True
            self._links.append((keep, len("".join(self.plain))))
            self._open.append(tag)
        elif tag == "br":
            self.plain.append("\n")
            self.rich.append("<br>")
        elif tag == "img":
            alt = dict(attrs).get("alt") or ""
            self.plain.append(alt)
            self.rich.append(_html.escape(alt, quote=False))

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "img"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _DROP:
            self._drop = max(0, self._drop - 1)
            return
        if self._drop or tag not in self._open:
            return
        while self._open:
            top = self._open.pop()
            if top in _STYLE:
                self.rich.append("</%s>" % _STYLE[top])
            elif top == "a":
                href, start = self._links.pop()
                if href:
                    self.rich.append("</a>")
                    text = "".join(self.plain)[start:]
                    if text != href:
                        self.plain.append(" (%s)" % href)
            if top == tag:
                break

    def handle_data(self, data: str) -> None:
        if self._drop:
            return
        data = data.replace("\xa0", " ")
        self.plain.append(data)
        self.rich.append(_html.escape(data, quote=False).replace("\n", "<br>"))

    def finish(self) -> Outgoing:
        self.close()
        while self._open:  # unclosed tags
            self.handle_endtag(self._open[-1])
        body = "".join(self.plain).strip()
        formatted = "".join(self.rich).strip() if self.styled else None
        emote = body.startswith(_EMOTE) and len(body) > len(_EMOTE)
        if emote:
            body = body[len(_EMOTE):]
            if formatted is not None:
                formatted = formatted[len(_EMOTE):] if formatted.startswith(_EMOTE) else None
        return Outgoing(body, formatted, emote)


def convert_outgoing(html: str) -> Outgoing:
    converter = _Converter()
    converter.feed(html)
    return converter.finish()
