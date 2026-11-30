"""Entry points called by the C host plugin (host/pymatrix.c)."""
import gi

gi.require_version("Pgi", "1.0")
from gi.repository import Pgi

from . import log
from .bridge import Bridge
from .protocol import MatrixProtocol

_bridge: Bridge | None = None
_protocol: MatrixProtocol | None = None


def load() -> bool:
    global _bridge, _protocol
    Pgi.add_account_option_string("Homeserver URL (empty: from the user ID)", "homeserver", "")
    Pgi.add_account_option_string("Device name", "device_name", "Pidgin (purple-matrix)")
    Pgi.add_account_option_bool("Show reactions", "show_reactions", True)
    Pgi.add_account_option_int("Lines of history shown when a conversation opens (0: none)", "history_lines", 30)
    Pgi.add_action("verify", "Verify this session...")
    _bridge = Bridge()
    _bridge.start()
    _protocol = MatrixProtocol(_bridge)
    Pgi.set_protocol(_protocol)
    log.info("loaded")
    return True


def unload() -> bool:
    global _bridge, _protocol
    Pgi.set_protocol(None)
    if _bridge is not None:
        _bridge.stop()
    _bridge = _protocol = None
    log.info("unloaded")
    return True
