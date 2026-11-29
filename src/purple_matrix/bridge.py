"""Main thread <-> asyncio thread.

libpurple is single-threaded: every libpurple/Pgi call must run on the GLib
main thread. Network and crypto work runs on one asyncio loop in a dedicated
thread. ``run`` goes main -> loop, ``to_main`` goes loop -> main.
"""
import asyncio
import concurrent.futures
import threading
from typing import Any, Callable, Coroutine

from gi.repository import GLib

from . import log


class Bridge:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        ready = threading.Event()

        def runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            try:
                loop.run_forever()
            finally:
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.close()

        self._thread = threading.Thread(target=runner, name="pymatrix-asyncio", daemon=True)
        self._thread.start()
        ready.wait()

    def stop(self, timeout: float = 5.0) -> None:
        """Cancel outstanding tasks, stop the loop and join the thread."""
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return

        async def cancel_all() -> None:
            current = asyncio.current_task()
            tasks = [t for t in asyncio.all_tasks() if t is not current]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            asyncio.run_coroutine_threadsafe(cancel_all(), loop).result(timeout)
        except concurrent.futures.TimeoutError:
            log.warning("asyncio tasks did not cancel within %.1fs" % timeout)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout)
        if thread.is_alive():
            log.warning("asyncio thread did not stop within %.1fs" % timeout)
        self._loop = self._thread = None

    def run(self, coro: Coroutine[Any, Any, Any]) -> "concurrent.futures.Future[Any]":
        """Schedule ``coro`` on the asyncio thread. Callable from any thread."""
        assert self._loop is not None, "bridge not started"
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    @staticmethod
    def to_main(fn: Callable[..., Any], *args: Any) -> None:
        """Run ``fn(*args)`` on the GLib main thread. Callable from any thread."""

        def call() -> bool:
            try:
                fn(*args)
            except Exception as exc:  # never let an exception escape into GLib
                log.error("main-thread callback %r failed: %r" % (fn, exc))
            return GLib.SOURCE_REMOVE

        GLib.idle_add(call)
