"""Single sign-on against a real Synapse whose identity provider is a mock CAS server (the browser is played by
the test)."""
import asyncio

import pytest

from purple_matrix.matrix_backend.errors import ErrorKind, MatrixError
from purple_matrix.matrix_backend.session import AccountConfig, MatrixSession
from purple_matrix.matrix_backend import sso


def session_for(synapse, username, open_url, password=None, **kwargs):
    config = AccountConfig(username, password, synapse.url, "pytest SSO", **kwargs)
    return MatrixSession(config, None, None, open_url)


def test_signing_in_through_the_browser(synapse):
    async def main():
        opened = []

        def open_url(url):
            opened.append(url)
            asyncio.get_running_loop().run_in_executor(None, synapse.sign_in_with_browser, url, "sso-alice")

        session = session_for(synapse, "@sso-alice:localhost", open_url)
        try:
            creds = await session.connect()
        finally:
            await session.close()
        assert creds.user_id == "@sso-alice:localhost" and creds.access_token
        assert len(opened) == 1 and "/login/sso/redirect?redirectUrl=http%3A%2F%2F127.0.0.1%3A" in opened[0]
        assert synapse.devices(creds.user_id) == [creds.device_id]

        # The saved session works without the browser.
        again = session_for(synapse, "@sso-alice:localhost", lambda url: pytest.fail("the browser was opened"))
        again._stored = creds
        try:
            assert (await again.connect()).device_id == creds.device_id
        finally:
            await again.close()

    asyncio.run(main())


def test_a_sign_in_that_is_never_finished_times_out(synapse, monkeypatch):
    monkeypatch.setattr(sso, "SSO_TIMEOUT_S", 0.5)

    async def main():
        session = session_for(synapse, "@nobody-signs-in:localhost", lambda url: None)
        with pytest.raises(MatrixError) as raised:
            await session.connect()
        await session.close()
        assert raised.value.kind is ErrorKind.AUTHENTICATION_FAILED and "not finished" in raised.value.message

    asyncio.run(main())


def test_without_a_password_and_without_a_way_to_show_a_page_the_error_says_what_is_missing(synapse):
    async def main():
        session = session_for(synapse, "@someone:localhost", None)
        with pytest.raises(MatrixError) as raised:
            await session.connect()
        await session.close()
        assert "password" in raised.value.message

    asyncio.run(main())


def test_a_password_for_a_server_without_password_login_points_to_the_browser(synapse, monkeypatch):
    """Only the hint is under test: nio is told that the server offers SSO alone."""
    import nio

    async def login_info(self):
        return nio.LoginInfoResponse(["m.login.sso"])

    monkeypatch.setattr(nio.AsyncClient, "login_info", login_info)

    async def main():
        session = session_for(synapse, "@someone:localhost", None, password="secret")
        with pytest.raises(MatrixError) as raised:
            await session.connect()
        await session.close()
        assert raised.value.kind is ErrorKind.AUTHENTICATION_IMPOSSIBLE and "password empty" in raised.value.message

    asyncio.run(main())
