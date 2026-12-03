"""log.py: the level mapping onto Pidgin's debug window."""
from gi.repository import Pgi

from purple_matrix import log


def test_each_function_uses_its_debug_level():
    log.misc("a")
    log.info("b")
    log.warning("c")
    log.error("d")
    assert [call[1] for call in Pgi.calls] == [
        Pgi.DebugLevel.MISC,
        Pgi.DebugLevel.INFO,
        Pgi.DebugLevel.WARNING,
        Pgi.DebugLevel.ERROR,
    ]
    assert [call[2] for call in Pgi.calls] == ["pymatrix"] * 4
    assert [call[3] for call in Pgi.calls] == ["a", "b", "c", "d"]
