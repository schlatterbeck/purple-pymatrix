"""MatrixSession against a real Synapse."""
import asyncio

import pytest

from purple_matrix.matrix_backend.errors import ErrorKind, MatrixError
from purple_matrix.matrix_backend.session import AccountConfig, MatrixSession


def config(synapse, user, password="pw"):
    return AccountConfig("@%s:localhost" % user, password, synapse.url, "pytest device")


async def connect(cfg, stored=None):
    session = MatrixSession(cfg, stored)
    try:
        return await session.connect()
    finally:
        await session.close()


def test_login_creates_exactly_one_device(synapse):
    user_id = synapse.register("login-user", "pw")
    creds = asyncio.run(connect(config(synapse, "login-user")))
    assert creds.user_id == user_id
    assert synapse.devices(user_id) == [creds.device_id]


def test_saved_session_is_reused_without_a_new_device(synapse):
    user_id = synapse.register("restore-user", "pw")
    first = asyncio.run(connect(config(synapse, "restore-user")))
    second = asyncio.run(connect(config(synapse, "restore-user", password=None), first))
    assert second == first
    assert synapse.devices(user_id) == [first.device_id]


def test_revoked_session_logs_in_again_on_the_same_device(synapse):
    user_id = synapse.register("revoked-user", "pw")
    cfg = config(synapse, "revoked-user")
    first = asyncio.run(connect(cfg))

    async def revoke():
        session = MatrixSession(cfg, first)
        await session.connect()
        await session.client.logout()  # invalidates the token and deletes the device
        await session.close()

    asyncio.run(revoke())
    second = asyncio.run(connect(cfg, first))
    assert second.access_token != first.access_token
    assert synapse.devices(user_id) == [second.device_id]


def test_wrong_password(synapse):
    synapse.register("wrongpw-user", "pw")
    with pytest.raises(MatrixError) as info:
        asyncio.run(connect(config(synapse, "wrongpw-user", password="not-it")))
    assert info.value.kind is ErrorKind.AUTHENTICATION_FAILED


def test_unknown_user(synapse):
    with pytest.raises(MatrixError) as info:
        asyncio.run(connect(config(synapse, "nobody-here")))
    assert info.value.kind is ErrorKind.AUTHENTICATION_FAILED
