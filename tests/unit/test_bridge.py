"""bridge.py: the asyncio thread and the hop back to the main thread."""
import asyncio
import concurrent.futures
import threading

import pytest
from gi.repository import Pgi

from purple_matrix.bridge import Bridge


async def _return_thread():
    return threading.get_ident()


async def _forever():
    await asyncio.Event().wait()


def test_run_before_start_asserts():
    coro = _return_thread()
    try:
        with pytest.raises(AssertionError):
            Bridge().run(coro)
    finally:
        coro.close()


def test_run_executes_on_the_asyncio_thread():
    bridge = Bridge()
    bridge.start()
    thread = bridge._thread
    try:
        assert bridge.run(_return_thread()).result(5) != threading.get_ident()
        assert thread.is_alive()
    finally:
        bridge.stop()
    assert bridge._loop is None and bridge._thread is None
    assert not thread.is_alive()


def test_stop_cancels_outstanding_tasks():
    bridge = Bridge()
    bridge.start()
    future = bridge.run(_forever())
    bridge.stop(timeout=5)
    with pytest.raises(concurrent.futures.CancelledError):
        future.result(5)


def test_stop_without_start_is_a_no_op():
    Bridge().stop()


def test_to_main_runs_the_callback():
    seen = []
    Bridge.to_main(seen.append, "x")
    assert seen == ["x"]


def test_to_main_swallows_errors():
    def explode():
        raise RuntimeError("boom")

    Bridge.to_main(explode)
    assert any(call[1] == Pgi.DebugLevel.ERROR for call in Pgi.calls)
