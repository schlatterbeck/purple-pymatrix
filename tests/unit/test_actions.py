"""RoomActions against a fake homeserver: rate limits and failures."""
import asyncio

import nio
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from purple_matrix.matrix_backend.actions import RoomActions, SendError
from purple_matrix.render.outbound import Outgoing
from test_session import free_port

ROOM = "!room:hs"


class FakeServer:
    def __init__(self, responses):
        self.responses = list(responses)  # (status, json) per request, the last one repeats
        self.requests = []
        app = web.Application()
        app.router.add_put("/_matrix/client/v3/rooms/{room}/send/{type}/{txn}", self._send)
        self.port = free_port()
        self.server = TestServer(app, host="127.0.0.1", port=self.port)

    async def _send(self, request):
        self.requests.append((request.match_info["txn"], await request.json()))
        status, body = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return web.json_response(body, status=status)


def run(fake, scenario, start=True):
    async def main():
        if start:
            await fake.server.start_server()
        client = nio.AsyncClient("http://127.0.0.1:%d" % fake.port, "@me:hs",
                                 config=nio.AsyncClientConfig(max_limit_exceeded=0, max_timeouts=0, request_timeout=5))
        client.restore_login("@me:hs", "DEV", "token")
        client.rooms[ROOM] = nio.MatrixRoom(ROOM, "@me:hs")
        try:
            return await scenario(RoomActions(client))
        finally:
            await client.close()
            if start:
                await fake.server.close()

    return asyncio.run(main())


LIMITED = (429, {"errcode": "M_LIMIT_EXCEEDED", "error": "slow down", "retry_after_ms": 30})
OK = (200, {"event_id": "$sent"})


def test_a_short_rate_limit_is_waited_out_and_the_same_transaction_is_retried():
    fake = FakeServer([LIMITED, LIMITED, OK])
    event_id = run(fake, lambda a: a.send_message(ROOM, Outgoing("hi", None, False)))
    assert event_id == "$sent"
    assert len(fake.requests) == 3 and len({txn for txn, _ in fake.requests}) == 1  # idempotent retries


def test_a_long_rate_limit_is_reported_instead_of_blocking():
    fake = FakeServer([(429, {"errcode": "M_LIMIT_EXCEEDED", "error": "slow down", "retry_after_ms": 60_000})])

    async def scenario(actions):
        with pytest.raises(SendError) as info:
            await actions.send_message(ROOM, Outgoing("hi", None, False))
        return info.value.message

    assert "rate limiting" in run(fake, scenario)
    assert len(fake.requests) == 1


def test_an_unreachable_homeserver_is_reported_as_such():
    async def scenario(actions):
        with pytest.raises(SendError) as info:
            await actions.send_message(ROOM, Outgoing("hi", None, False))
        return info.value.message

    assert "Cannot reach the homeserver" in run(FakeServer([OK]), scenario, start=False)


def test_server_errors_carry_their_code():
    fake = FakeServer([(400, {"errcode": "M_TOO_LARGE", "error": "big"})])

    async def scenario(actions):
        with pytest.raises(SendError) as info:
            await actions.send_message(ROOM, Outgoing("x" * 10, None, False))
        return info.value.message

    assert run(fake, scenario) == "The message is too large."
