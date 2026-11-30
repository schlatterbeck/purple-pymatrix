import pytest

from purple_matrix.render.html import plain_to_html, sanitize_html


@pytest.mark.parametrize(
    "source, expected",
    [
        ("<p>Hello <b>bold</b> <em>it</em></p><p>second</p>", "Hello <b>bold</b> <i>it</i><br>second"),
        ("<strong>a</strong><del>b</del><u>c</u>", "<b>a</b><s>b</s><u>c</u>"),
        ('<a href="https://x.org/?a=1&b=2">link</a>', '<a href="https://x.org/?a=1&amp;b=2">link</a>'),
        ("line1<br>line2<br/>line3", "line1<br>line2<br>line3"),
        ("<ul><li>a</li><li>b <i>c</i></li></ul>", "\u2022 a<br>\u2022 b <i>c</i>"),
        ("<ol><li>x</li><li>y</li></ol>", "1. x<br>2. y"),
        ("<blockquote>q1<br>q2</blockquote>after", "&gt; q1<br>&gt; q2<br>after"),
        ("<pre><code>l1\n  l2</code></pre>", "l1<br>  l2"),
        ("<h1>Title</h1>text", "<b>Title</b><br>text"),
        ('<img alt="cat" src="mxc://x/y"> and <img src="mxc://x/z">', "[image: cat] and [image]"),
        ("<span data-mx-spoiler>secret</span> <font color=red>red</font>", "secret red"),
        ("a\n\n   b", "a b"),  # insignificant whitespace collapses
    ],
)
def test_sanitize_keeps_the_supported_subset_and_flattens_the_rest(source, expected):
    assert sanitize_html(source) == expected


@pytest.mark.parametrize(
    "source, expected",
    [
        ("before<script>alert(1)</script>after", "beforeafter"),
        ("<style>b{}</style>x", "x"),
        ("<mx-reply><blockquote>old <b>quote</b></blockquote></mx-reply>reply", "reply"),
        ('<a href="javascript:alert(1)">click</a>', "click"),
        ('<a href=" JavaScript:alert(1)">click</a>', "click"),
        ('<a href="data:text/html,x">click</a>', "click"),
        ('<a href="https://x.org" onclick="evil()">ok</a>', '<a href="https://x.org">ok</a>'),
        ('<a href=\'https://x.org/"><script>\'>ok</a>', '<a href="https://x.org/&quot;&gt;&lt;script&gt;">ok</a>'),
        ("&lt;script&gt;alert(1)&lt;/script&gt;", "&lt;script&gt;alert(1)&lt;/script&gt;"),
        ('<b onmouseover="x">bold</b>', "<b>bold</b>"),
        ("<b>unclosed <i>tags", "<b>unclosed <i>tags</i></b>"),
        ("stray</b> end</i> tags", "stray end tags"),
        ("<unknown-tag>kept text</unknown-tag>", "kept text"),
    ],
)
def test_sanitize_never_lets_markup_through(source, expected):
    assert sanitize_html(source) == expected


def test_output_only_contains_whitelisted_tags():
    nasty = '<div><svg onload=x><iframe src=y></iframe></svg><p style="a">t</p><form><input></form></div>'
    out = sanitize_html(nasty)
    assert "<" not in out.replace("<br>", "").replace("<b>", "").replace("</b>", "")


def test_plain_text_is_escaped_and_newlines_become_breaks():
    assert plain_to_html("a < b & c > d\nnext\r\nlast") == "a &lt; b &amp; c &gt; d<br>next<br>last"
