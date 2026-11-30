"""A throw-away local Synapse (from .venv-synapse, see dev/setup-synapse.sh)."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SYNAPSE_PYTHON = ROOT / ".venv-synapse" / "bin" / "python"
SERVER_NAME = "localhost"
ADMIN = ("admin", "admin-password")

_CONFIG = """\
server_name: "{server_name}"
public_baseurl: "http://127.0.0.1:{port}/"
pid_file: "{dir}/homeserver.pid"
listeners:
  - port: {port}
    tls: false
    type: http
    bind_addresses: ["127.0.0.1"]
    resources:
      - names: [client]
database:
  name: sqlite3
  args:
    database: "{dir}/homeserver.db"
media_store_path: "{dir}/media"
signing_key_path: "{dir}/signing.key"
registration_shared_secret: "test-shared-secret"
report_stats: false
suppress_key_server_warning: true
trusted_key_servers: []
rc_login:
  address: {{per_second: 1000, burst_count: 1000}}
  account: {{per_second: 1000, burst_count: 1000}}
  failed_attempts: {{per_second: 1000, burst_count: 1000}}
rc_message: {{per_second: 1000, burst_count: 1000}}
rc_joins:
  local: {{per_second: 1000, burst_count: 1000}}
  remote: {{per_second: 1000, burst_count: 1000}}
rc_invites:
  per_room: {{per_second: 1000, burst_count: 1000}}
  per_user: {{per_second: 1000, burst_count: 1000}}
  per_issuer: {{per_second: 1000, burst_count: 1000}}
cas_config:
  enabled: true
  server_url: "http://127.0.0.1:{cas_port}"
sso:
  client_whitelist:
    - "http://127.0.0.1:"
"""


class MockCas:
    """A CAS single-sign-on server that signs in whoever it is told to: the identity provider of the SSO tests.

    ``/login`` sends the browser straight back with a ticket naming the user; ``/proxyValidate`` (what Synapse
    asks) says who the ticket is for."""

    def __init__(self):
        import http.server
        import threading
        import urllib.parse

        outer = self
        self.user = "nobody"

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(url.query)
                if url.path == "/login":
                    service = query["service"][0]
                    glue = "&" if "?" in service else "?"
                    self.send_response(302)
                    self.send_header("Location", service + glue + "ticket=ST-" + urllib.parse.quote(outer.user))
                    self.end_headers()
                elif url.path in ("/proxyValidate", "/serviceValidate"):
                    user = query["ticket"][0][len("ST-"):]
                    body = (
                        "<cas:serviceResponse xmlns:cas='http://www.yale.edu/tp/cas'><cas:authenticationSuccess>"
                        "<cas:user>%s</cas:user></cas:authenticationSuccess></cas:serviceResponse>" % user
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/xml")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def _request(method, url, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


class Synapse:
    def __init__(self, directory: Path, port: int, cas: "MockCas | None" = None):
        self.dir = directory
        self.port = port
        self.cas = cas
        self.url = "http://127.0.0.1:%d" % port
        self.process: subprocess.Popen | None = None
        self._admin_token: str | None = None
        self._registration_devices: dict[str, str] = {}
        self._registered_names: set[str] = set()

    def start(self) -> None:
        (self.dir / "homeserver.yaml").write_text(
            _CONFIG.format(server_name=SERVER_NAME, dir=self.dir, port=self.port, cas_port=self.cas.port)
        )
        env = dict(os.environ, PYTHONPATH="")
        subprocess.run(
            [str(SYNAPSE_PYTHON), "-m", "synapse._scripts.generate_signing_key", "-o", str(self.dir / "signing.key")],
            check=True, env=env, capture_output=True,
        )
        log = open(self.dir / "synapse.log", "wb")
        self.process = subprocess.Popen(
            [str(SYNAPSE_PYTHON), "-m", "synapse.app.homeserver", "-c", str(self.dir / "homeserver.yaml")],
            cwd=self.dir, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("Synapse exited:\n" + (self.dir / "synapse.log").read_text()[-3000:])
            try:
                _request("GET", self.url + "/_matrix/client/versions")
                break
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.3)
        else:
            raise RuntimeError("Synapse did not start:\n" + (self.dir / "synapse.log").read_text()[-3000:])
        self.register(*ADMIN, admin=True)

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(20)
            except subprocess.TimeoutExpired:
                self.process.kill()

    def register(self, user: str, password: str, admin: bool = False) -> str:
        """Create a user through the shared-secret admin API; returns the Matrix ID."""
        import hashlib
        import hmac

        nonce = _request("GET", self.url + "/_synapse/admin/v1/register")["nonce"]
        mac = hmac.new(b"test-shared-secret", digestmod=hashlib.sha1)
        mac.update(b"\x00".join(p.encode() for p in (nonce, user, password, "admin" if admin else "notadmin")))
        result = _request(
            "POST", self.url + "/_synapse/admin/v1/register",
            {"nonce": nonce, "username": user, "password": password, "admin": admin, "mac": mac.hexdigest()},
        )
        # Registration logs the new user in; ignore that device when counting the client's devices.
        self._registration_devices[result["user_id"]] = result["device_id"]
        self._registered_names.add(user)
        return result["user_id"]

    def sign_in_with_browser(self, url: str, cas_user: str) -> None:
        """What a person does in the browser: open ``url`` (the homeserver's SSO redirect), sign in as ``cas_user``
        at the identity provider, and, if the homeserver asks, confirm. Ends at the client's loopback page."""
        import html
        import re

        self.cas.user = cas_user
        with urllib.request.urlopen(url, timeout=30) as response:
            page = response.read().decode()
        link = re.search(r'href="([^"]*loginToken=[^"]*)"', page)
        if link is not None:  # the confirmation page ("Continue to your account")
            urllib.request.urlopen(html.unescape(link.group(1)), timeout=30).read()

    def devices(self, user_id: str) -> list[str]:
        """Device IDs of a user created by the client under test (not the one made by registration)."""
        if self._admin_token is None:
            login = _request("POST", self.url + "/_matrix/client/v3/login", {
                "type": "m.login.password",
                "identifier": {"type": "m.id.user", "user": ADMIN[0]},
                "password": ADMIN[1],
            })
            self._admin_token = login["access_token"]
        result = _request("GET", "%s/_synapse/admin/v2/users/%s/devices" % (self.url, urllib.request.quote(user_id)),
                          token=self._admin_token)
        ignored = self._registration_devices.get(user_id)
        return sorted(d["device_id"] for d in result["devices"] if d["device_id"] != ignored)


@pytest.fixture(scope="session")
def synapse(tmp_path_factory):
    if not SYNAPSE_PYTHON.exists():
        pytest.skip("no local Synapse: run dev/setup-synapse.sh")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cas = MockCas()
    server = Synapse(tmp_path_factory.mktemp("synapse"), port, cas)
    server.start()
    yield server
    server.stop()
    cas.stop()


JSPEER_DIR = ROOT / "dev" / "jspeer"


class JsPeer:
    """A matrix-js-sdk client (the engine of Element Web) in a Node process: an independent peer for
    end-to-end encryption and verification. See dev/jspeer/peer.mjs."""

    def __init__(self):
        import queue
        import threading

        self.process = subprocess.Popen(
            ["node", "peer.mjs"], cwd=JSPEER_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
        )
        self.events = []
        self.stderr = []
        self._queue = queue.Queue()
        self._ids = iter(range(1, 10**9))
        self._replies = {}
        self._condition = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.stderr.extend(self.process.stderr), daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            with self._condition:
                if "id" in message:
                    self._replies[message["id"]] = message
                else:
                    self.events.append(message)
                self._condition.notify_all()

    def call(self, cmd, timeout=60, **args):
        call_id = next(self._ids)
        self.process.stdin.write(json.dumps({"id": call_id, "cmd": cmd, **args}) + "\n")
        self.process.stdin.flush()
        with self._condition:
            if not self._condition.wait_for(lambda: call_id in self._replies, timeout):
                raise AssertionError("js peer did not answer %s; stderr: %s" % (cmd, "".join(self.stderr)[-1500:]))
            reply = self._replies.pop(call_id)
        if "error" in reply:
            raise AssertionError("js peer %s failed: %s" % (cmd, reply["error"]))
        return reply

    def wait_for(self, predicate, what, timeout=30):
        """The first event satisfying ``predicate`` (also one that already happened)."""
        with self._condition:
            found = []

            def check():
                found[:] = [e for e in self.events if predicate(e)]
                return bool(found)

            if not self._condition.wait_for(check, timeout):
                raise AssertionError("timed out waiting for %s; events: %r; stderr: %s" % (
                    what, self.events[-15:], "".join(self.stderr)[-1500:]))
            return found[0]

    def messages(self, room_id=None):
        return [e for e in self.events if e.get("event") == "message" and (room_id is None or e["room_id"] == room_id)]

    def stop(self):
        try:
            self.call("quit", timeout=10)
        except Exception:
            pass
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()


@pytest.fixture
def jspeer_factory(synapse):
    """Logs js peers in; each is stopped at the end of the test."""
    if not (JSPEER_DIR / "node_modules").exists():
        pytest.skip("no js peer: run dev/setup-jspeer.sh")
    peers = []

    def make(name, device_name="js peer", cross_signing=False):
        if name not in synapse._registered_names:
            synapse.register(name, "pw")
        peer = JsPeer()
        peer.wait_for(lambda e: e.get("event") == "started", "the js peer to start")
        info = peer.call("login", homeserver=synapse.url, user=name, password="pw", device_name=device_name,
                         cross_signing=cross_signing)
        peer.user_id, peer.device_id = info["user_id"], info["device_id"]
        peers.append(peer)
        return peer

    yield make
    for peer in peers:
        peer.stop()
