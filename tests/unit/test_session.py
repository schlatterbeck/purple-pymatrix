"""MatrixSession against an in-process fake homeserver (loopback HTTP)."""
import asyncio
import socket

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from purple_matrix.matrix_backend import session as session_mod
from purple_matrix.matrix_backend.errors import ErrorKind, MatrixError
from purple_matrix.matrix_backend.session import (
    AccountConfig,
    Credentials,
    MatrixSession,
    normalise_homeserver_url,
    parse_username,
)

USER_ID = "@alice:example.org"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeHomeserver:
    def __init__(self, flows=("m.login.password",), password="pw"):
        self.flows = flows
        self.password = password
        self.rate_limit_ms = None
        self.valid_tokens = set()
        self.logins = []  # JSON bodies of POST /login
        self.whoami_calls = 0
        self.well_known_base = None  # set to advertise a different base URL
        app = web.Application()
        app.router.add_get("/_matrix/client/v3/login", self._login_flows)
        app.router.add_post("/_matrix/client/v3/login", self._login)
        app.router.add_get("/_matrix/client/v3/account/whoami", self._whoami)
        app.router.add_get("/.well-known/matrix/client", self._well_known)
        self.port = free_port()
        self.server = TestServer(app, host="127.0.0.1", port=self.port)

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.port

    async def _login_flows(self, request):
        return web.json_response({"flows": [{"type": t} for t in self.flows]})

    async def _login(self, request):
        body = await request.json()
        self.logins.append(body)
        if self.rate_limit_ms:
            return web.json_response(
                {"errcode": "M_LIMIT_EXCEEDED", "error": "Too many requests", "retry_after_ms": self.rate_limit_ms},
                status=429,
            )
        if body.get("password") != self.password:
            return web.json_response({"errcode": "M_FORBIDDEN", "error": "Invalid username or password"}, status=403)
        token = "token-%d" % len(self.logins)
        self.valid_tokens.add(token)
        return web.json_response(
            {"user_id": USER_ID, "access_token": token, "device_id": body.get("device_id") or "NEWDEVICE"}
        )

    async def _whoami(self, request):
        self.whoami_calls += 1
        token = request.headers.get("Authorization", "")[len("Bearer "):]
        if token not in self.valid_tokens:
            return web.json_response({"errcode": "M_UNKNOWN_TOKEN", "error": "Unknown token"}, status=401)
        return web.json_response({"user_id": USER_ID, "device_id": "DEV"})

    async def _well_known(self, request):
        return web.json_response({"m.homeserver": {"base_url": self.well_known_base or self.url}})


def run_with_server(fake, scenario):
    async def main():
        await fake.server.start_server()
        try:
            return await scenario()
        finally:
            await fake.server.close()

    return asyncio.run(main())


def config(fake, password="pw", username=USER_ID, homeserver=None):
    return AccountConfig(username, password, fake.url if homeserver is None else homeserver, "test device")


async def connect(cfg, stored=None):
    session = MatrixSession(cfg, stored)
    try:
        return await session.connect()
    finally:
        await session.close()


def error_of(fake, cfg, stored=None):
    async def scenario():
        with pytest.raises(MatrixError) as info:
            await connect(cfg, stored)
        return info.value

    return run_with_server(fake, scenario)


# -- pure helpers ---------------------------------------------------------------
@pytest.mark.parametrize(
    "typed, expected",
    [
        ("@alice:example.org", ("@alice:example.org", "example.org")),
        ("alice:example.org", ("@alice:example.org", "example.org")),
        ("@alice:example.org:8448", ("@alice:example.org:8448", "example.org:8448")),
        ("alice", ("alice", None)),
        ("@alice", ("alice", None)),
    ],
)
def test_parse_username(typed, expected):
    assert parse_username(typed) == expected


@pytest.mark.parametrize("typed", ["", "@", "@:example.org", "alice:", "al ice:example.org"])
def test_parse_username_rejects(typed):
    with pytest.raises(MatrixError) as info:
        parse_username(typed)
    assert info.value.kind is ErrorKind.INVALID_USERNAME


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("https://matrix.example.org/", "https://matrix.example.org"),
        ("matrix.example.org", "https://matrix.example.org"),
        ("https://example.org/_synapse/", "https://example.org/_synapse"),
        ("http://localhost:8008", "http://localhost:8008"),
        ("http://127.0.0.1:8008/", "http://127.0.0.1:8008"),
        ("http://[::1]:8008", "http://[::1]:8008"),
    ],
)
def test_normalise_homeserver_url(raw, expected):
    assert normalise_homeserver_url(raw) == expected


@pytest.mark.parametrize("raw", ["http://matrix.example.org", "ftp://example.org", "https://", "https://example.org:99999"])
def test_normalise_homeserver_url_rejects(raw):
    with pytest.raises(MatrixError) as info:
        normalise_homeserver_url(raw)
    assert info.value.kind is ErrorKind.INVALID_SETTINGS


# -- login ----------------------------------------------------------------------
def test_password_login_returns_credentials():
    fake = FakeHomeserver()
    cfg = config(fake)
    creds = run_with_server(fake, lambda: connect(cfg))
    assert (creds.user_id, creds.access_token, creds.homeserver) == (USER_ID, "token-1", fake.url)
    assert creds.session_key == cfg.session_key
    assert fake.logins[0]["identifier"]["user"] == USER_ID
    assert fake.logins[0]["initial_device_display_name"] == "test device"


def test_wrong_password_is_an_authentication_failure():
    fake = FakeHomeserver()
    err = error_of(fake, config(fake, password="nope"))
    assert err.kind is ErrorKind.AUTHENTICATION_FAILED


def test_missing_password_without_saved_session():
    fake = FakeHomeserver()
    err = error_of(fake, config(fake, password=None))
    assert err.kind is ErrorKind.AUTHENTICATION_FAILED
    assert fake.logins == []


def test_rate_limit_is_temporary_and_reports_the_wait():
    fake = FakeHomeserver()
    fake.rate_limit_ms = 2500
    err = error_of(fake, config(fake))
    assert err.kind is ErrorKind.NETWORK
    assert "3 s" in err.message


def test_sso_only_server_is_reported_as_impossible():
    fake = FakeHomeserver(flows=("m.login.sso",))
    err = error_of(fake, config(fake))
    assert err.kind is ErrorKind.AUTHENTICATION_IMPOSSIBLE
    assert "m.login.sso" in err.message
    assert fake.logins == []


def test_unreachable_homeserver_is_a_network_error():
    cfg = AccountConfig(USER_ID, "pw", "http://127.0.0.1:%d" % free_port(), "d")  # nothing listens there
    with pytest.raises(MatrixError) as info:
        asyncio.run(connect(cfg))
    assert info.value.kind is ErrorKind.NETWORK


def test_localpart_needs_a_homeserver_url():
    cfg = AccountConfig("alice", "pw", "", "d")
    with pytest.raises(MatrixError) as info:
        asyncio.run(connect(cfg))
    assert info.value.kind is ErrorKind.INVALID_SETTINGS


# -- saved sessions -------------------------------------------------------------
def saved(fake, cfg, token="saved-token", device="SAVEDDEV"):
    fake.valid_tokens.add(token)
    return Credentials(USER_ID, device, token, fake.url, cfg.session_key)


def test_valid_saved_token_is_reused_without_logging_in():
    fake = FakeHomeserver()
    cfg = config(fake, password=None)  # no password needed once a session is saved
    stored = saved(fake, cfg)
    creds = run_with_server(fake, lambda: connect(cfg, stored))
    assert creds == stored
    assert fake.logins == [] and fake.whoami_calls == 1


def test_rejected_saved_token_falls_back_to_password_and_keeps_the_device():
    fake = FakeHomeserver()
    cfg = config(fake)
    stored = saved(fake, cfg)
    fake.valid_tokens.clear()  # the server revoked it
    creds = run_with_server(fake, lambda: connect(cfg, stored))
    assert creds.access_token != stored.access_token
    assert fake.logins[0]["device_id"] == "SAVEDDEV"
    assert creds.device_id == "SAVEDDEV"


def test_rejected_saved_token_without_password_fails_authentication():
    fake = FakeHomeserver()
    cfg = config(fake, password=None)
    stored = saved(fake, cfg)
    fake.valid_tokens.clear()
    assert error_of(fake, cfg, stored).kind is ErrorKind.AUTHENTICATION_FAILED


def test_saved_session_of_other_settings_is_ignored():
    fake = FakeHomeserver()
    cfg = config(fake)
    stored = Credentials(USER_ID, "OLDDEV", "tok", fake.url, "some other account settings")
    fake.valid_tokens.add("tok")
    creds = run_with_server(fake, lambda: connect(cfg, stored))
    assert fake.whoami_calls == 0
    assert creds.device_id == "NEWDEVICE"


def test_network_error_while_checking_the_saved_session_is_not_an_authentication_failure():
    fake = FakeHomeserver()  # never started: connection refused
    cfg = config(fake, password=None)
    stored = saved(fake, cfg)
    with pytest.raises(MatrixError) as info:
        asyncio.run(connect(cfg, stored))
    assert info.value.kind is ErrorKind.NETWORK


# -- discovery ------------------------------------------------------------------
def test_homeserver_is_discovered_through_well_known(monkeypatch):
    fake = FakeHomeserver()
    cfg = config(fake, username="@alice:example.org", homeserver="")
    monkeypatch.setattr(session_mod, "_discovery_base", lambda server: fake.url)
    creds = run_with_server(fake, lambda: connect(cfg))
    assert creds.homeserver == fake.url


def test_failed_discovery_keeps_using_the_saved_homeserver(monkeypatch):
    fake = FakeHomeserver()
    cfg = config(fake, password=None, username="@alice:example.org", homeserver="")
    stored = saved(fake, cfg)
    # The well-known lookup hits a path the fake does not serve (404).
    monkeypatch.setattr(session_mod, "_discovery_base", lambda server: fake.url + "/nowhere")
    creds = run_with_server(fake, lambda: connect(cfg, stored))
    assert creds == stored
