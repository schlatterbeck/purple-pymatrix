"""Recording stand-ins for the libpurple objects and the asyncio bridge the glue talks to."""
import asyncio

from purple_matrix.matrix_backend.events import Line, RoomState


async def _never():
    await asyncio.sleep(0)


async def _result(value, exception):
    if exception is not None:
        raise exception
    return value


def _drive(coro):
    """Run a coroutine that only awaits fakes (no event loop needed)."""
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


class FakeAccount:
    """``Pgi.Account`` with the string/bool/int settings the glue reads."""

    def __init__(self, username="@alice:example.org", password="pw", strings=None, bools=None, ints=None,
                 protocol_id="prpl-pymatrix"):
        self.username = username
        self.password = password
        self.strings = dict(strings or {})
        self.bools = dict(bools or {})
        self.ints = dict(ints or {})
        self.protocol_id = protocol_id
        self.connection = FakeConnection(self)

    def get_username(self):
        return self.username

    def get_password(self):
        return self.password

    def get_connection(self):
        return self.connection

    def get_protocol_id(self):
        return self.protocol_id

    def get_string(self, key, default=None):
        return self.strings.get(key, default)

    def set_string(self, key, value):
        self.strings[key] = value

    def get_bool(self, key, default=False):
        return self.bools.get(key, default)

    def get_int(self, key, default=0):
        return self.ints.get(key, default)


class FakeConnection:
    """``Pgi.Connection``: records every method the glue calls on it."""

    def __init__(self, account=None):
        self.calls = []
        self.account = account
        self.add_image_result = 7
        self.fail_on = {}  # method name -> exception to raise instead of recording

    def get_account(self):
        return self.account

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*args):
            exception = self.fail_on.get(name)
            if exception is not None:
                raise exception
            self.calls.append((name, args))
            return self.add_image_result if name == "add_image" else None

        return call

    def called(self, name):
        return [args for called_name, args in self.calls if called_name == name]


class FakeFuture:
    """``concurrent.futures.Future`` that only completes when a test says so."""

    def __init__(self):
        self._callbacks = []
        self._result = None
        self._exception = None
        self._done = False
        self.cancelled = False

    def add_done_callback(self, fn):
        if self._done:
            fn(self)
        else:
            self._callbacks.append(fn)

    def result(self, timeout=None):
        if self._exception is not None:
            raise self._exception
        return self._result

    def set_result(self, value):
        self._result = value
        self._done = True
        for fn in self._callbacks:
            fn(self)

    def set_exception(self, exception):
        self._exception = exception
        self._done = True
        for fn in self._callbacks:
            fn(self)

    def cancel(self):
        self.cancelled = True


class FakeBridge:
    """``Bridge`` without the asyncio thread: ``run`` records the coroutine, ``to_main`` runs now.

    By default the coroutine is only closed (tests complete the returned future themselves); with
    ``execute=True`` it is driven right away, which is how a whole action with its callbacks completes.
    """

    def __init__(self, execute=False):
        self.coros = []
        self.futures = []
        self.delivered = []
        self.execute = execute

    def run(self, coro):
        self.coros.append(coro)
        future = FakeFuture()
        self.futures.append(future)
        if not self.execute:
            coro.close()
            return future
        try:
            future.set_result(_drive(coro))
        except BaseException as exception:
            future.set_exception(exception)
        return future

    def to_main(self, fn, *args):
        self.delivered.append((fn, args))
        fn(*args)


class FakeActions:
    """``RoomActions``: records the call and returns a coroutine with the configured result."""

    def __init__(self):
        self.calls = []
        self.results = {}
        self.fail = {}

    def _record(self, name, *args):
        self.calls.append((name, args))
        return _result(self.results.get(name), self.fail.get(name))

    def called(self, name):
        return [args for called_name, args in self.calls if called_name == name]

    def send_message(self, room_id, outgoing):
        return self._record("send_message", room_id, outgoing)

    def set_typing(self, room_id, typing):
        return self._record("set_typing", room_id, typing)

    def set_topic(self, room_id, topic):
        return self._record("set_topic", room_id, topic)

    def join_room(self, ref):
        return self._record("join_room", ref)

    def mark_direct(self, user_id, room_id):
        return self._record("mark_direct", user_id, room_id)

    def leave_room(self, room_id):
        return self._record("leave_room", room_id)

    def send_receipt(self, room_id, event_id):
        return self._record("send_receipt", room_id, event_id)

    def start_direct(self, user_id):
        return self._record("start_direct", user_id)


class FakeSync:
    """``SyncLoop``: records the call and returns a coroutine the fake bridge closes."""

    def __init__(self):
        self.calls = []

    def _record(self, name, *args):
        self.calls.append((name, args))
        return _never()

    def called(self, name):
        return [args for called_name, args in self.calls if called_name == name]

    def history(self, room_id, lines):
        return self._record("history", room_id, lines)

    def fetch_members(self, room_id):
        return self._record("fetch_members", room_id)


class FakeVerification:
    """``VerificationManager``: records the call and returns a coroutine the fake bridge closes."""

    def __init__(self):
        self.calls = []

    def _record(self, name, *args):
        self.calls.append((name, args))
        return _never()

    def called(self, name):
        return [args for called_name, args in self.calls if called_name == name]

    def request(self):
        return self._record("request")

    def accept(self, tx_id):
        return self._record("accept", tx_id)

    def decline(self, tx_id):
        return self._record("decline", tx_id)

    def confirm(self, tx_id, ok):
        return self._record("confirm", tx_id, ok)


def room_state(room_id="!room:hs", name="Room", topic="", alias=None, is_direct=False, peer_id=None,
               members=(), joined_count=None, own_label="Me", encrypted=False):
    members = tuple(members)
    return RoomState(
        room_id=room_id,
        name=name,
        topic=topic,
        alias=alias,
        is_direct=is_direct,
        peer_id=peer_id,
        members=members,
        joined_count=len(members) if joined_count is None else joined_count,
        own_label=own_label,
        encrypted=encrypted,
    )


def line(room_id="!room:hs", event_id="e1", kind="message", html="hi", own=False, sender_label="Bob",
         ts_ms=1_700_000_000_000, **kwargs):
    return Line(
        room_id=room_id,
        ts_ms=ts_ms,
        event_id=event_id,
        kind=kind,
        sender_id="@bob:hs",
        sender_label=sender_label,
        html=html,
        own=own,
        delayed=False,
        **kwargs,
    )
