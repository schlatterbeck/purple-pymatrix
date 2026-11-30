"""Surviving short network outages and suspend/resume. No libpurple/PyGObject imports."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, TypeVar

from .errors import ErrorKind, MatrixError

log = logging.getLogger(__name__)

T = TypeVar("T")

BACKOFF_FIRST_S = 2.0
BACKOFF_MAX_S = 60.0
GIVE_UP_AFTER_S = 180.0  # then the connection fails and libpurple's own reconnect takes over
RESUME_CHECK_S = 5.0
RESUME_JUMP_S = 20.0  # the wall clock ran this much faster than the monotonic one: the machine slept

# Names, so that tests can replace the clocks.
wall_clock = time.time
monotonic_clock = time.monotonic


class Resumed(Exception):
    """The machine woke up from suspend while a request was in flight; its connection is most likely dead."""


async def _watch_for_resume() -> None:
    """Returns when the machine seems to have slept (Linux' monotonic clock does not run while suspended)."""
    wall, mono = wall_clock(), monotonic_clock()
    while True:
        await asyncio.sleep(RESUME_CHECK_S)
        now_wall, now_mono = wall_clock(), monotonic_clock()
        if (now_wall - wall) - (now_mono - mono) > RESUME_JUMP_S:
            return
        wall, mono = now_wall, now_mono


async def abort_on_resume(request: Awaitable[T]) -> T:
    """Await ``request``; raise ``Resumed`` (and cancel it) if the machine wakes up meanwhile."""
    task = asyncio.ensure_future(request)
    watch = asyncio.ensure_future(_watch_for_resume())
    try:
        await asyncio.wait({task, watch}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            return task.result()
        raise Resumed()
    finally:
        for pending in (task, watch):
            if not pending.done():
                pending.cancel()
        await asyncio.gather(task, watch, return_exceptions=True)


async def retry_while_offline(
    attempt: Callable[[], Awaitable[T]],
    classify: Callable[[T], MatrixError | None],
    *,
    describe_exception: Callable[[Exception], MatrixError],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    give_up_after: float | None = None,
) -> T:
    """Call ``attempt`` until it neither raises a network error nor returns a response ``classify`` calls one.

    ``classify`` returns the error for a response that means "try again" (the homeserver is busy or
    unreachable) and ``None`` for any other response, which is returned. Waits 2 s, 4 s, ... 60 s between
    attempts, and raises the last error after ``give_up_after`` seconds of failures. After a resume from
    suspend it tries again at once.
    """
    give_up_after = GIVE_UP_AFTER_S if give_up_after is None else give_up_after
    delay = BACKOFF_FIRST_S
    started: float | None = None
    while True:
        try:
            result = await attempt()
        except Resumed:
            log.info("the machine woke up; trying again")
            started, delay = None, BACKOFF_FIRST_S
            continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = describe_exception(exc)
            if error.kind is not ErrorKind.NETWORK:
                raise error from exc
            cause: MatrixError = error
        else:
            retry = classify(result)
            if retry is None:
                return result
            cause = retry
        now = monotonic_clock()
        started = now if started is None else started
        if now - started >= give_up_after:
            raise cause
        log.warning("%s; trying again in %.0f s", cause.message, delay)
        await sleep(delay)
        delay = min(delay * 2, BACKOFF_MAX_S)
