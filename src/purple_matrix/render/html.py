"""Matrix ``formatted_body`` -> the small HTML subset that libpurple/Pidgin renders safely.

Output contains only ``<b> <i> <u> <s> <a href> <br>`` and escaped text; everything
else is flattened to text (lists become bullets, quotes get a "> " prefix, ...).
"""
from __future__ import annotations

import html as _html
import re
from html.parser import HTMLParser

_INLINE = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "s": "s", "strike": "s", "del": "s"}
_DROP = {"script", "style", "head", "title", "template", "noscript", "mx-reply"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCKS = {"p", "div", "pre", "blockquote", "ul", "ol", "li", "table", "tr", "details", "summary", "section"}
_SAFE_SCHEMES = ("http:", "https:", "mailto:", "matrix:")
_WS = re.compile(r"\s+")


def escape(text: str) -> str:
    return _html.escape(text, quote=False)


def plain_to_html(text: str) -> str:
    return escape(text.replace("\r\n", "\n")).replace("\n", "<br>")


class _Sanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._stack: list[tuple[str, str | None]] = []  # (source tag, emitted tag or None)
        self._drop_tag: str | None = None
        self._drop_depth = 0
        self._pre = 0
        self._quote = 0
        self._lists: list[list] = []  # [ordered, next number]
        self._line_start = True

    # -- output helpers --------------------------------------------------------
    def _emit(self, markup: str) -> None:
        if self._line_start and self._quote:
            self.out.append("&gt; ")
        self._line_start = False
        self.out.append(markup)

    def _newline(self) -> None:
        if self.out and not self._line_start:
            self.out.append("<br>")
        self._line_start = True

    def _hard_newline(self) -> None:
        self.out.append("<br>")
        self._line_start = True

    # -- parser callbacks --------------------------------------------------------
    def handle_data(self, data: str) -> None:
        if self._drop_tag:
            return
        if self._pre:
            for i, line in enumerate(data.split("\n")):
                if i:
                    self._hard_newline()
                if line:
                    self._emit(escape(line))
            return
        data = _WS.sub(" ", data)
        if self._line_start:
            data = data.lstrip()
        if data:
            self._emit(escape(data))

    def handle_starttag(self, tag: str, attrs) -> None:
        if self._drop_tag:
            if tag == self._drop_tag:
                self._drop_depth += 1
            return
        if tag in _DROP:
            self._drop_tag, self._drop_depth = tag, 1
            return
        if tag in _INLINE:
            self._emit("<%s>" % _INLINE[tag])
            self._stack.append((tag, _INLINE[tag]))
        elif tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href.lower().startswith(_SAFE_SCHEMES):
                self._emit('<a href="%s">' % _html.escape(href, quote=True))
                self._stack.append((tag, "a"))
            else:
                self._stack.append((tag, None))
        elif tag == "br":
            self._hard_newline()
        elif tag == "hr":
            self._newline()
            self._emit("---")
            self._newline()
        elif tag == "img":
            alt = (dict(attrs).get("alt") or "").strip()
            self._emit(escape("[image: %s]" % alt if alt else "[image]"))
        elif tag in _HEADINGS:
            self._newline()
            self._emit("<b>")
            self._stack.append((tag, "b"))
        elif tag in _BLOCKS or tag in ("td", "th"):
            if tag in ("td", "th"):
                if not self._line_start:
                    self._emit(" ")
                return
            self._newline()
            if tag == "pre":
                self._pre += 1
            elif tag == "blockquote":
                self._quote += 1
            elif tag in ("ul", "ol"):
                self._lists.append([tag == "ol", 1])
            elif tag == "li":
                bullet = "\u2022 "
                if self._lists and self._lists[-1][0]:
                    bullet = "%d. " % self._lists[-1][1]
                    self._lists[-1][1] += 1
                self._emit(bullet)
            self._stack.append((tag, None))

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "hr", "img"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._drop_tag:
            if tag == self._drop_tag:
                self._drop_depth -= 1
                if self._drop_depth == 0:
                    self._drop_tag = None
            return
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                break
        else:
            return  # stray end tag
        while len(self._stack) > i:
            source, emitted = self._stack.pop()
            if emitted:
                self.out.append("</%s>" % emitted)
            if source in _HEADINGS or source in _BLOCKS:
                if source == "pre":
                    self._pre -= 1
                elif source == "blockquote":
                    self._quote -= 1
                elif source in ("ul", "ol") and self._lists:
                    self._lists.pop()
                self._newline()

    def result(self) -> str:
        self.close()
        while self._stack:
            _source, emitted = self._stack.pop()
            if emitted:
                self.out.append("</%s>" % emitted)
        text = "".join(self.out)
        text = re.sub(r"(<br>)+$", "", text)
        return re.sub(r"(<br>){3,}", "<br><br>", text).strip()


def sanitize_html(source: str) -> str:
    parser = _Sanitizer()
    parser.feed(source)
    return parser.result()
