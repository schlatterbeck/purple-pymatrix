"""plugin.py: the entry points the C host calls, without a running libpurple."""
import logging

import pytest
from gi.repository import Pgi

from purple_matrix import plugin
from purple_matrix.protocol import MatrixProtocol


class RecordingBridge:
    def __init__(self):
        self.calls = []
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def to_main(self, fn, *args):
        self.calls.append((fn, args))


@pytest.fixture
def bridges(monkeypatch):
    made = []

    class Bridge(RecordingBridge):
        def __init__(self):
            super().__init__()
            made.append(self)

    monkeypatch.setattr(plugin, "Bridge", Bridge)
    yield made
    if plugin._bridge is not None:
        plugin.unload()


def test_load_registers_the_options_and_the_protocol(bridges):
    assert plugin.load() is True
    assert bridges[0].started
    assert isinstance(Pgi.protocol, MatrixProtocol)
    assert Pgi.protocol._bridge is bridges[0]
    assert ("add_account_option_string", "Homeserver URL (empty: from the user ID)", "homeserver", "") in Pgi.calls
    assert ("add_account_option_string", "Device name", "device_name", "Pidgin (pymatrix)") in Pgi.calls
    assert ("add_account_option_bool", "Show reactions", "show_reactions", True) in Pgi.calls
    assert (
        "add_account_option_int",
        "Lines of history shown when a conversation opens (0: none)",
        "history_lines",
        30,
    ) in Pgi.calls
    assert ("add_action", "verify", "Verify this session...") in Pgi.calls
    assert Pgi.calls[-1] == ("debug", Pgi.DebugLevel.INFO, "pymatrix", "loaded")


def test_unload_stops_the_bridge(bridges):
    plugin.load()
    assert plugin.unload() is True
    assert Pgi.protocol is None
    assert bridges[0].stopped
    assert plugin._bridge is None and plugin._protocol is None
    assert Pgi.calls[-1] == ("debug", Pgi.DebugLevel.INFO, "pymatrix", "unloaded")


def test_debug_handler_routes_by_level():
    bridge = RecordingBridge()
    handler = plugin._DebugLogHandler(bridge)
    for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL):
        handler.emit(logging.LogRecord("nio.crypto", level, __file__, 1, "text %s", ("x",), None))
    assert [call[0] for call in bridge.calls] == [
        plugin.log.info,
        plugin.log.info,
        plugin.log.warning,
        plugin.log.error,
        plugin.log.error,
    ]
    assert bridge.calls[0][1] == ("nio.crypto: text x",)


def test_debug_handler_swallows_errors(monkeypatch):
    class Broken(RecordingBridge):
        def to_main(self, fn, *args):
            raise RuntimeError("no main loop")

    handler = plugin._DebugLogHandler(Broken())
    handled = []
    monkeypatch.setattr(handler, "handleError", handled.append)
    record = logging.LogRecord("nio", logging.ERROR, __file__, 1, "text", (), None)
    handler.emit(record)
    assert handled == [record]


def test_attach_and_detach_logging():
    names = ("purple_matrix", "nio", "nio.crypto")
    saved = {name: logging.getLogger(name).level for name in names}
    try:
        plugin._attach_logging(RecordingBridge())
        handler = plugin._handler
        assert handler in logging.getLogger("purple_matrix").handlers
        assert handler in logging.getLogger("nio").handlers
        assert logging.getLogger("purple_matrix").level == logging.INFO
        assert logging.getLogger("nio").level == logging.WARNING
        assert logging.getLogger("nio.crypto").level == logging.INFO
    finally:
        plugin._detach_logging()
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)
    assert plugin._handler is None
    assert handler not in logging.getLogger("purple_matrix").handlers
    assert handler not in logging.getLogger("nio").handlers
