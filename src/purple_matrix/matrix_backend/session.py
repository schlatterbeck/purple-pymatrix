"""Log in to a homeserver (password, or a previously saved access token).

No libpurple/PyGObject imports: everything here runs on the asyncio thread and
is unit-testable on its own.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import ssl
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import aiohttp
import nio

from .errors import ErrorKind, MatrixError
from .sso import receive_login_token

log = logging.getLogger(__name__)

REQUEST_TIMEOUT = 30.0
_TOKEN_REJECTED = ("M_UNKNOWN_TOKEN", "M_MISSING_TOKEN")


@dataclass(frozen=True)
class AccountConfig:
    username: str  # as typed in the account dialog: "@alice:example.org", "alice:example.org" or "alice"
    password: str | None
    homeserver_url: str  # "" = discover from the server part of the user ID
    device_name: str
    # End-to-end encryption keys live here (None: encryption is off and encrypted rooms are unusable).
    store_dir: Path | None = None
    pickle_key: str | None = None  # protects the keys in the store

    @property
    def session_key(self) -> str:
        """Identifies the settings a saved session belongs to."""
        return f"{self.username}\n{self.homeserver_url}"


@dataclass(frozen=True)
class Credentials:
    """A logged-in session that can be saved and restored."""

    user_id: str
    device_id: str
    access_token: str
    homeserver: str
    session_key: str


def parse_username(username: str) -> tuple[str, str | None]:
    """Return ``(user, server_name)``: a full MXID plus its server, or a bare localpart plus ``None``."""
    name = username.strip()
    body = name[1:] if name.startswith("@") else name
    local, sep, server = body.partition(":")
    if not local or (sep and not server) or any(c.isspace() for c in name):
        raise MatrixError(
            ErrorKind.INVALID_USERNAME,
            "Invalid Matrix ID %r; use @user:server or a plain user name plus a homeserver URL." % username,
        )
    if sep:
        return "@%s:%s" % (local, server), server
    return local, None


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalise_homeserver_url(raw: str) -> str:
    """Validate a homeserver URL and strip the trailing slash (nio appends paths to it).

    Plain HTTP is accepted for loopback addresses only: the password would
    otherwise cross the network in the clear.
    """
    url = raw.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
        raise MatrixError(ErrorKind.INVALID_SETTINGS, "Invalid homeserver URL %r." % raw)
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise MatrixError(
            ErrorKind.INVALID_SETTINGS,
            "Refusing plain HTTP to %s: it is only allowed for localhost. Use https://." % parts.hostname,
        )
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def _discovery_base(server_name: str) -> str:
    """Where ``/.well-known/matrix/client`` of ``server_name`` is looked up (patched in tests)."""
    return "https://" + server_name


def error_from_response(resp: nio.ErrorResponse) -> MatrixError:
    code = resp.status_code
    if code in ("M_FORBIDDEN", *_TOKEN_REJECTED):
        return MatrixError(ErrorKind.AUTHENTICATION_FAILED, "Wrong user name or password.")
    if code in ("M_USER_DEACTIVATED", "M_USER_LOCKED", "M_USER_SUSPENDED"):
        return MatrixError(ErrorKind.AUTHENTICATION_FAILED, "This account is deactivated, locked or suspended (%s)." % code)
    if code == "M_INVALID_USERNAME":
        return MatrixError(ErrorKind.INVALID_USERNAME, resp.message)
    if code == "M_LIMIT_EXCEEDED":
        wait = " Retry in %d s." % -(-resp.retry_after_ms // 1000) if resp.retry_after_ms else ""
        return MatrixError(ErrorKind.NETWORK, "The homeserver is rate limiting this client." + wait)
    if code is None:
        return MatrixError(ErrorKind.NETWORK, "Unexpected response from the homeserver (is the URL right?).")
    return MatrixError(ErrorKind.OTHER, "%s: %s" % (code, resp.message))


def error_from_exception(exc: Exception) -> MatrixError:
    if isinstance(exc, (ssl.SSLError, aiohttp.ClientSSLError)):
        return MatrixError(ErrorKind.ENCRYPTION, "TLS error while contacting the homeserver: %s" % exc)
    if isinstance(exc, aiohttp.InvalidURL):
        return MatrixError(ErrorKind.INVALID_SETTINGS, "Invalid homeserver URL: %s" % exc)
    if isinstance(exc, (aiohttp.ClientError, OSError)):  # includes asyncio.TimeoutError
        return MatrixError(ErrorKind.NETWORK, "Cannot reach the homeserver: %s" % (exc or type(exc).__name__))
    return MatrixError(ErrorKind.OTHER, "Unexpected error: %r" % exc)


class MatrixSession:
    """One account's connection to its homeserver. Create and use on the asyncio thread."""

    def __init__(
        self,
        config: AccountConfig,
        stored: Credentials | None = None,
        progress: Callable[[str], None] | None = None,
        open_url: Callable[[str], None] | None = None,
    ) -> None:
        """``open_url`` shows a web page to the user (needed for single sign-on); called on the asyncio thread."""
        self._config = config
        self._open_url = open_url
        self._stored = stored if stored is not None and stored.session_key == config.session_key else None
        self._progress = progress or (lambda text: None)
        self._clients: list[nio.AsyncClient] = []
        self.client: nio.AsyncClient | None = None

    # ---------------------------------------------------------------------
    def _new_client(
        self, homeserver: str, user: str = "", device_id: str | None = None, with_store: bool = False
    ) -> nio.AsyncClient:
        """A client; ``with_store`` gives it the end-to-end encryption key store (if configured)."""
        store_dir = self._config.store_dir if with_store else None
        if store_dir is not None:
            store_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        client = nio.AsyncClient(
            homeserver,
            user,
            device_id=device_id or "",
            store_path=str(store_dir) if store_dir is not None else "",
            config=nio.AsyncClientConfig(
                max_limit_exceeded=0,  # report 429 instead of sleeping inside nio
                max_timeouts=0,
                request_timeout=REQUEST_TIMEOUT,
                encryption_enabled=store_dir is not None,
                pickle_key=self._config.pickle_key or "",
            ),
        )
        self._clients.append(client)
        return client

    async def _discard(self, client: nio.AsyncClient) -> None:
        self._clients.remove(client)
        await client.close()

    async def close(self) -> None:
        for client in list(self._clients):
            await self._discard(client)
        self.client = None

    # ---------------------------------------------------------------------
    async def connect(self) -> Credentials:
        """Log in and return the credentials to save. Raises ``MatrixError``."""
        try:
            return await self._connect()
        except (MatrixError, asyncio.CancelledError):
            raise
        except Exception as exc:
            log.debug("connect failed", exc_info=True)
            raise error_from_exception(exc) from exc

    async def _resolve_homeserver(self, server_name: str | None) -> str:
        if self._config.homeserver_url:
            return normalise_homeserver_url(self._config.homeserver_url)
        if server_name is None:
            raise MatrixError(
                ErrorKind.INVALID_SETTINGS,
                "Enter your full Matrix ID (@user:server) or set the homeserver URL.",
            )
        self._progress("Looking up the homeserver")
        probe = self._new_client(_discovery_base(server_name))
        try:
            resp = await probe.discovery_info()
        except Exception:  # not fatal: the real request below reports network problems
            log.debug("well-known lookup failed", exc_info=True)
            resp = None
        finally:
            await self._discard(probe)
        if isinstance(resp, nio.DiscoveryInfoResponse):
            return normalise_homeserver_url(resp.homeserver_url)
        if self._stored is not None and self._stored.user_id.endswith(":" + server_name):
            return self._stored.homeserver
        return _discovery_base(server_name)

    async def _connect(self) -> Credentials:
        cfg = self._config
        user, server_name = parse_username(cfg.username)
        homeserver = await self._resolve_homeserver(server_name)
        stored = self._stored
        device_id = stored.device_id if stored is not None else None

        if stored is not None and stored.homeserver == homeserver:
            self._progress("Checking the saved session")
            client = self._new_client(homeserver, stored.user_id, stored.device_id, with_store=True)
            client.restore_login(stored.user_id, stored.device_id, stored.access_token)
            resp = await client.whoami()
            if isinstance(resp, nio.WhoamiResponse) and resp.user_id == stored.user_id:
                self.client = client
                return stored
            if isinstance(resp, nio.WhoamiResponse) or resp.status_code in _TOKEN_REJECTED:
                log.info("saved access token was rejected; logging in again")
                await self._discard(client)
            else:
                raise error_from_response(resp)

        client = self._new_client(homeserver, user, device_id, with_store=True)
        self._progress("Checking login methods")
        info = await client.login_info()
        flows = info.flows if isinstance(info, nio.LoginInfoResponse) else None  # None: ask for what we have
        if cfg.password:
            if flows is not None and "m.login.password" not in flows:
                hint = " Leave the password empty to sign in with your browser." if "m.login.sso" in flows else ""
                raise MatrixError(
                    ErrorKind.AUTHENTICATION_IMPOSSIBLE,
                    "The homeserver does not offer password login (it offers: %s).%s" % (", ".join(flows), hint),
                )
            self._progress("Logging in")
            resp = await client.login(cfg.password, device_name=cfg.device_name)
        elif flows is not None and "m.login.sso" in flows and self._open_url is not None:
            self._progress("Waiting for the sign-in in your browser")
            token = await receive_login_token(self._open_url, homeserver)
            self._progress("Logging in")
            resp = await client.login(token=token, device_name=cfg.device_name)
        else:
            raise MatrixError(
                ErrorKind.AUTHENTICATION_FAILED,
                "A password is required: there is no saved session and the homeserver does not offer "
                "single sign-on.",
            )
        if not isinstance(resp, nio.LoginResponse):
            raise error_from_response(resp)
        self.client = client
        return Credentials(resp.user_id, resp.device_id, resp.access_token, homeserver, cfg.session_key)
