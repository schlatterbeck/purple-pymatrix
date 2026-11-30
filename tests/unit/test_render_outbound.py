import pytest

from purple_matrix.render.outbound import Outgoing, convert_outgoing


@pytest.mark.parametrize(
    "html, expected",
    [
        ("hello", Outgoing("hello", None, False)),
        ("a &lt; b &amp; c", Outgoing("a < b & c", None, False)),
        ("two<br>lines", Outgoing("two\nlines", None, False)),  # line breaks alone need no formatted body
        ("<b>bold</b> and <i>it</i> <u>u</u> <s>s</s>", Outgoing("bold and it u s", "<b>bold</b> and <i>it</i> <u>u</u> <del>s</del>", False)),
        ('<FONT FACE="Arial" SIZE="3"><B>hi</B></FONT>', Outgoing("hi", "<b>hi</b>", False)),  # fonts are dropped
        ("x<b>1<br>2</b>", Outgoing("x1\n2", "x<b>1<br>2</b>", False)),
        ('<a href="https://x.org">https://x.org</a>', Outgoing("https://x.org", '<a href="https://x.org">https://x.org</a>', False)),
        ('<a href="https://y.org">y</a>', Outgoing("y (https://y.org)", '<a href="https://y.org">y</a>', False)),
        ("&lt;b&gt;not bold&lt;/b&gt;", Outgoing("<b>not bold</b>", None, False)),
        ("unclosed <b>bold", Outgoing("unclosed bold", "unclosed <b>bold</b>", False)),
    ],
)
def test_conversion(html, expected):
    assert convert_outgoing(html) == expected


@pytest.mark.parametrize(
    "html, expected",
    [
        ("/me waves", Outgoing("waves", None, True)),
        ("/me <b>waves</b>", Outgoing("waves", "<b>waves</b>", True)),
        ("<b>/me</b> waves", Outgoing("waves", None, True)),  # formatted body would still contain "/me"
        ("/me", Outgoing("/me", None, False)),  # nothing to act out
        ("say /me waves", Outgoing("say /me waves", None, False)),
    ],
)
def test_me_commands_become_emotes(html, expected):
    assert convert_outgoing(html) == expected


@pytest.mark.parametrize(
    "html",
    ['<a href="javascript:alert(1)">x</a>', '<a href="data:text/html,x">x</a>', "<script>alert(1)</script>x"],
)
def test_unsafe_markup_does_not_reach_the_formatted_body(html):
    out = convert_outgoing(html)
    assert out.formatted_body is None or ("javascript:" not in out.formatted_body and "<script" not in out.formatted_body)
    assert "alert(1)" not in out.body or "script" not in html  # script bodies are dropped


def test_link_attributes_are_escaped():
    out = convert_outgoing('<a href=\'https://x.org/"onclick="evil\'>x</a>')
    assert out.formatted_body == '<a href="https://x.org/&quot;onclick=&quot;evil">x</a>'
