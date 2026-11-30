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
"""


def _request(method, url, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


class Synapse:
    def __init__(self, directory: Path, port: int):
        self.dir = directory
        self.port = port
        self.url = "http://127.0.0.1:%d" % port
        self.process: subprocess.Popen | None = None
        self._admin_token: str | None = None
        self._registration_devices: dict[str, str] = {}

    def start(self) -> None:
        (self.dir / "homeserver.yaml").write_text(
            _CONFIG.format(server_name=SERVER_NAME, dir=self.dir, port=self.port)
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
        return result["user_id"]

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
    server = Synapse(tmp_path_factory.mktemp("synapse"), port)
    server.start()
    yield server
    server.stop()
