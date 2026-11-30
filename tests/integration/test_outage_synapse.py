"""The sync loop through a network that goes away and comes back."""
import asyncio

import pytest

from purple_matrix.matrix_backend import retry
from purple_matrix.matrix_backend.errors import ErrorKind, MatrixError
from purple_matrix.matrix_backend.session import AccountConfig, MatrixSession
from test_sync_synapse import Account, login


class Proxy:
    """A TCP forwarder to Synapse that can be cut and restored on the same port."""

    def __init__(self, target_port):
        self.target_port = target_port
        self.port = None
        self.server = None
        self.connections = set()

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", self.port or 0, reuse_address=True)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _serve(self, reader, writer):
        try:
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.target_port)
        except OSError:
            writer.close()
            return
        self.connections.update({writer, up_writer})

        async def pipe(src, dst):
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, asyncio.CancelledError):
                pass
            finally:
                dst.close()

        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

    async def cut(self):
        self.server.close()
        for writer in list(self.connections):
            writer.close()
        self.connections.clear()
        await self.server.wait_closed()

    async def restore(self):
        await self.start()


@pytest.fixture(autouse=True)
def quick_backoff(monkeypatch):
    monkeypatch.setattr(retry, "BACKOFF_FIRST_S", 0.2)
    monkeypatch.setattr(retry, "BACKOFF_MAX_S", 0.5)


async def connect_through(proxy, synapse, name):
    synapse.register(name, "pw")
    session = MatrixSession(AccountConfig("@%s:localhost" % name, "pw", "http://127.0.0.1:%d" % proxy.port, "pytest"))
    return Account(session, await session.connect())


async def peer_in_room_with(synapse, me, name):
    session, creds = await login(synapse, name)
    peer = Account(session, creds)
    room = await peer.make_room_with(me, name="Outage")
    return peer, room


def test_the_sync_loop_survives_an_outage_and_delivers_what_was_missed(synapse, tmp_path):
    async def main():
        proxy = Proxy(synapse.port)
        await proxy.start()
        me = await connect_through(proxy, synapse, "outage-me")
        peer, room = await peer_in_room_with(synapse, me, "outage-peer")
        try:
            me.start_sync(tmp_path)
            await me.synced()
            await peer.send(room, "before")
            await me.collector.wait(lambda: me.collector.lines(), "the first message")

            await proxy.cut()
            await peer.send(room, "during the outage")
            await asyncio.sleep(1.0)  # several failed attempts
            assert not me.task.done()
            await proxy.restore()

            await me.collector.wait(lambda: len(me.collector.lines()) == 2, "the message from the outage")
            assert [l.html for l in me.collector.lines()] == ["before", "during the outage"]
            assert not me.task.done()
        finally:
            if me.task and not me.task.done():
                await me.stop_sync()
            await me.session.close()
            await peer.session.close()
            await proxy.cut()

    asyncio.run(main())


def test_a_long_outage_ends_in_a_network_error_for_libpurple_to_handle(synapse, tmp_path, monkeypatch):
    monkeypatch.setattr(retry, "GIVE_UP_AFTER_S", 1.0)

    async def main():
        proxy = Proxy(synapse.port)
        await proxy.start()
        me = await connect_through(proxy, synapse, "outage2-me")
        try:
            me.start_sync(tmp_path)
            await me.synced()
            await proxy.cut()
            with pytest.raises(MatrixError) as raised:
                await asyncio.wait_for(me.task, 20)
            assert raised.value.kind is ErrorKind.NETWORK
        finally:
            await me.session.close()

    asyncio.run(main())
