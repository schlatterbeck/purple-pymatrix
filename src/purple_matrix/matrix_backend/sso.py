"""Single sign-on in the user's browser with a loopback redirect. No libpurple/PyGObject imports.

The client opens ``<homeserver>/_matrix/client/v3/login/sso/redirect?redirectUrl=http://127.0.0.1:<port>/``;
after the sign-in the homeserver sends the browser back there with ``?loginToken=...``, which then goes to
``/login`` as ``m.login.token``. This is the flow of the Matrix spec's "client login via SSO", also offered
by OIDC providers through the homeserver (or Matrix Authentication Service's compatibility layer).
"""
from __future__ import annotations

import asyncio
import urllib.parse
from typing import Callable

from aiohttp import web

from .errors import ErrorKind, MatrixError

SSO_TIMEOUT_S = 300.0

_DONE_PAGE = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Signed in</title></head><body>"
    "<h2>You are signed in.</h2><p>You can close this tab and return to your chat client.</p></body></html>"
)


def redirect_url(homeserver: str, loopback_url: str) -> str:
    return "%s/_matrix/client/v3/login/sso/redirect?%s" % (
        homeserver.rstrip("/"), urllib.parse.urlencode({"redirectUrl": loopback_url}))


async def receive_login_token(open_browser: Callable[[str], None], homeserver: str, timeout: float | None = None) -> str:
    """Listen on a loopback port, have ``open_browser(url)`` send the user to the homeserver's sign-in page and
    return the login token the homeserver hands back. Raises ``MatrixError`` when nothing arrives in time."""
    timeout = SSO_TIMEOUT_S if timeout is None else timeout
    token: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def callback(request: web.Request) -> web.Response:
        value = request.query.get("loginToken")
        if not value:
            return web.Response(status=400, text="No login token.", content_type="text/plain")
        if not token.done():
            token.set_result(value)
        return web.Response(text=_DONE_PAGE, content_type="text/html")

    app = web.Application()
    app.router.add_get("/", callback)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)  # loopback only: nobody else can deliver a token
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        open_browser(redirect_url(homeserver, "http://127.0.0.1:%d/" % port))
        try:
            return await asyncio.wait_for(token, timeout)
        except asyncio.TimeoutError:
            raise MatrixError(ErrorKind.AUTHENTICATION_FAILED, "The sign-in in the browser was not finished in time.") from None
    finally:
        await asyncio.sleep(0.1)  # let the answer reach the browser
        await runner.cleanup()
