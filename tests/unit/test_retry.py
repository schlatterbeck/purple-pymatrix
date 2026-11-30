"""Surviving outages: backoff, giving up, suspend/resume."""
import asyncio

import aiohttp
import pytest

from purple_matrix.matrix_backend import retry
from purple_matrix.matrix_backend.errors import ErrorKind, MatrixError
from purple_matrix.matrix_backend.session import error_from_exception


class Clock:
    """Time that only moves when the code sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(retry, "monotonic_clock", lambda: c.now)
    return c


def run(coro):
    return asyncio.run(coro)


def attempts(*outcomes):
    """A coroutine factory that raises or returns the given outcomes in turn."""
    remaining = list(outcomes)

    async def attempt():
        outcome = remaining.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return attempt


def test_a_network_error_is_retried_with_growing_pauses(clock):
    down = aiohttp.ClientConnectionError("no route")
    result = run(retry.retry_while_offline(
        attempts(down, down, down, down, "back"), lambda r: None,
        describe_exception=error_from_exception, sleep=clock.sleep))
    assert result == "back" and clock.sleeps == [2, 4, 8, 16]


def test_pauses_stop_growing_at_a_minute_and_the_effort_ends_after_a_few_minutes(clock):
    down = aiohttp.ClientConnectionError("no route")
    with pytest.raises(MatrixError) as raised:
        run(retry.retry_while_offline(
            attempts(*[down] * 50), lambda r: None, describe_exception=error_from_exception,
            sleep=clock.sleep, give_up_after=180))
    assert raised.value.kind is ErrorKind.NETWORK and "Cannot reach" in raised.value.message
    assert max(clock.sleeps) == 60 and 180 <= sum(clock.sleeps) < 180 + 60


def test_other_errors_are_not_retried(clock):
    with pytest.raises(MatrixError) as raised:
        run(retry.retry_while_offline(
            attempts(ValueError("a bug")), lambda r: None, describe_exception=error_from_exception, sleep=clock.sleep))
    assert raised.value.kind is ErrorKind.OTHER and clock.sleeps == []


def test_a_response_that_means_try_again_is_retried_and_others_are_returned(clock):
    busy = MatrixError(ErrorKind.NETWORK, "busy")
    result = run(retry.retry_while_offline(
        attempts("busy", "busy", "fine"), lambda r: busy if r == "busy" else None,
        describe_exception=error_from_exception, sleep=clock.sleep))
    assert result == "fine" and clock.sleeps == [2, 4]


def test_a_resume_from_suspend_abandons_the_request_at_once(monkeypatch):
    wall = {"now": 1000.0}
    mono = {"now": 50.0}
    monkeypatch.setattr(retry, "wall_clock", lambda: wall["now"])
    monkeypatch.setattr(retry, "monotonic_clock", lambda: mono["now"])
    monkeypatch.setattr(retry, "RESUME_CHECK_S", 0.01)

    async def hangs():
        await asyncio.sleep(3600)  # a request on a dead connection

    async def scenario():
        async def sleeper():
            await asyncio.sleep(0.05)
            wall["now"] += 3600  # the machine slept for an hour: only the wall clock noticed

        asyncio.ensure_future(sleeper())
        with pytest.raises(retry.Resumed):
            await retry.abort_on_resume(hangs())

    run(scenario())


def test_a_normal_request_is_not_disturbed_by_the_watcher(monkeypatch):
    monkeypatch.setattr(retry, "RESUME_CHECK_S", 0.01)

    async def quick():
        await asyncio.sleep(0.05)
        return "answer"

    assert run(retry.abort_on_resume(quick())) == "answer"
