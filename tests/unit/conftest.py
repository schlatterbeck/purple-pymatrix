"""Fake ``Pgi`` and ``GLib`` for the libpurple glue.

The Pgi typelib only exists inside the built host plugin (``host/pymatrix.c``), so the glue modules
(``bridge``, ``connection``, ``conversation``, ``log``, ``plugin``, ``protocol``, ``verification_ui``) cannot be
imported as they are here. Both namespaces are replaced before those modules are imported. The integration tests
never import the glue (they drive the real plugin in a subprocess), so the substitution stays inside the unit
tests.
"""
import enum
import sys
import types

import pytest

try:
    import gi
    import gi.repository

    _require_version = gi.require_version
except ImportError:  # the unit CI job has no PyGObject; the fakes below are all the glue needs
    gi = types.ModuleType("gi")
    gi.repository = types.ModuleType("gi.repository")
    sys.modules["gi"] = gi
    sys.modules["gi.repository"] = gi.repository
    _require_version = None


class GLibError(Exception):
    """Stand-in for ``GLib.Error``: the glue only catches it and reads ``.message``."""

    def __init__(self, message: str = "") -> None:
        super().__init__(message)
        self.message = message


class _GLib(types.ModuleType):
    SOURCE_REMOVE = False
    Error = GLibError

    def __init__(self) -> None:
        super().__init__("GLib")

    def idle_add(self, fn, *args, **kwargs):
        """Run the callback right away: unit tests have no main loop."""
        fn(*args)
        return 1


class _Protocol:
    """``Pgi.Protocol``: remembers the signals ``MatrixProtocol`` connects."""

    def __init__(self) -> None:
        self.handlers = {}

    def connect(self, signal, handler) -> None:
        self.handlers.setdefault(signal, []).append(handler)


class _Pgi(types.ModuleType):
    class DebugLevel(enum.IntEnum):
        MISC = 1
        INFO = 2
        WARNING = 3
        ERROR = 4

    class ConnectionError(enum.IntEnum):
        NETWORK = 1
        INVALID_USERNAME = 2
        AUTHENTICATION_FAILED = 3
        AUTHENTICATION_IMPOSSIBLE = 4
        ENCRYPTION = 5
        INVALID_SETTINGS = 6
        OTHER = 7

    class ConnectionState(enum.IntEnum):
        CONNECTING = 1
        CONNECTED = 2

    class ChatUserFlags(enum.IntFlag):
        NONE = 0
        OP = 1

    class MessageFlags(enum.IntFlag):
        NONE = 0
        SEND = 1
        RECV = 2
        REMOTE_SEND = 4
        DELAYED = 8
        ERROR = 16

    class TypingState(enum.IntEnum):
        NOT_TYPING = 0
        TYPING = 1

    Protocol = _Protocol
    Account = object
    Connection = object

    def __init__(self) -> None:
        super().__init__("Pgi")
        self.calls = []
        self.user_dir_path = "/tmp/purple-test"
        self.protocol = None

    def user_dir(self) -> str:
        return self.user_dir_path

    def debug(self, level, category, message) -> None:
        self.calls.append(("debug", level, category, message))

    def add_account_option_string(self, text, name, default) -> None:
        self.calls.append(("add_account_option_string", text, name, default))

    def add_account_option_bool(self, text, name, default) -> None:
        self.calls.append(("add_account_option_bool", text, name, default))

    def add_account_option_int(self, text, name, default) -> None:
        self.calls.append(("add_account_option_int", text, name, default))

    def add_action(self, action, text) -> None:
        self.calls.append(("add_action", action, text))

    def set_protocol(self, protocol) -> None:
        self.protocol = protocol


glib = _GLib()
pgi = _Pgi()

if _require_version is not None:

    def _require_version_without_pgi(namespace: str, version: str) -> None:
        if namespace != "Pgi":
            _require_version(namespace, version)

    gi.require_version = _require_version_without_pgi
else:
    gi.require_version = lambda namespace, version: None

gi.repository.GLib = glib
gi.repository.Pgi = pgi


@pytest.fixture(autouse=True)
def _fresh_fake_pgi():
    pgi.calls.clear()
    pgi.user_dir_path = "/tmp/purple-test"
    pgi.protocol = None
    yield
