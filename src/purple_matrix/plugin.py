"""Entry points called by the C host plugin (host/pymatrix.c)."""
import logging

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import Pgi

from . import log
from .bridge import Bridge
from .protocol import MatrixProtocol

_bridge: Bridge | None = None
_protocol: MatrixProtocol | None = None
_handler: logging.Handler | None = None


class _DebugLogHandler(logging.Handler):
    """Python's logging (nio's decryption messages included) into Pidgin's debug window (Help > Debug)."""

    def __init__(self, bridge: Bridge) -> None:
        super().__init__()
        self._bridge = bridge

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = "%s: %s" % (record.name, record.getMessage())
            write = log.error if record.levelno >= logging.ERROR else log.warning if record.levelno >= logging.WARNING else log.info
            self._bridge.to_main(write, text)  # logging happens on the asyncio thread; libpurple wants the main one
        except Exception:
            self.handleError(record)


def _attach_logging(bridge: Bridge) -> None:
    global _handler
    _handler = _DebugLogHandler(bridge)
    for name, level in (("purple_matrix", logging.INFO), ("nio", logging.WARNING), ("nio.crypto", logging.INFO)):
        logging.getLogger(name).setLevel(level)
    for name in ("purple_matrix", "nio"):  # nio.crypto reaches the handler of nio
        logging.getLogger(name).addHandler(_handler)


def _detach_logging() -> None:
    global _handler
    for name in ("purple_matrix", "nio"):
        logging.getLogger(name).removeHandler(_handler)
    _handler = None


def load() -> bool:
    global _bridge, _protocol
    Pgi.add_account_option_string("Homeserver URL (empty: from the user ID)", "homeserver", "")
    Pgi.add_account_option_string("Device name", "device_name", "Pidgin (pymatrix)")
    Pgi.add_account_option_bool("Show reactions", "show_reactions", True)
    Pgi.add_account_option_int("Lines of history shown when a conversation opens (0: none)", "history_lines", 30)
    Pgi.add_action("verify", "Verify this session...")
    _bridge = Bridge()
    _bridge.start()
    _attach_logging(_bridge)
    _protocol = MatrixProtocol(_bridge)
    Pgi.set_protocol(_protocol)
    log.info("loaded")
    return True


def unload() -> bool:
    global _bridge, _protocol
    Pgi.set_protocol(None)
    _detach_logging()
    if _bridge is not None:
        _bridge.stop()
    _bridge = _protocol = None
    log.info("unloaded")
    return True
