"""Login through the real plugin: Pidgin's libpurple core (headless harness) -> C host -> Pgi -> Python -> Synapse."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(os.environ.get("PYMATRIX_PROFILE", "/tmp/pymatrix-profile"))
HARNESS = ROOT / "build" / "dev" / "harness"

# libpurple connection error reasons (PurpleConnectionError)
NETWORK, INVALID_USERNAME, AUTHENTICATION_FAILED, INVALID_SETTINGS = 0, 1, 2, 7


@pytest.fixture(scope="module", autouse=True)
def installed_plugin():
    subprocess.run([str(ROOT / "dev" / "install.sh"), str(PROFILE)], check=True, capture_output=True)


@pytest.fixture
def run_harness(tmp_path):
    # A copy of the installed plugin per run: libpurple writes accounts.xml next to it.
    shutil.copytree(PROFILE / "plugins", tmp_path / "plugins")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}  # dependencies must come from the plugin

    def run(homeserver, user, password, *scenario):
        result = subprocess.run(
            [str(HARNESS), str(tmp_path), homeserver, user, password, *map(str, scenario)],
            capture_output=True, text=True, timeout=90, env=env,
        )
        lines = [line for line in result.stdout.splitlines() if line.startswith(("OK", "FAIL"))]
        return result.returncode, lines[-1] if lines else result.stdout + result.stderr[-2000:]

    return run


def test_login_saves_the_session(synapse, run_harness):
    user_id = synapse.register("plugin-login", "pw")
    code, line = run_harness(synapse.url, user_id, "pw", "login")
    assert (code, line.split()[0]) == (0, "OK"), line
    assert len(synapse.devices(user_id)) == 1


def test_reconnect_uses_the_saved_session_not_a_new_login(synapse, run_harness):
    user_id = synapse.register("plugin-reconnect", "pw")
    code, line = run_harness(synapse.url, user_id, "pw", "reconnect")
    assert (code, line.split()[0]) == (0, "OK"), line
    assert "connects=2" in line
    # The harness drops the password before the second connect, so that connect can only succeed
    # through the saved access token; and it must not have created another device.
    assert len(synapse.devices(user_id)) == 1


def test_wrong_password_is_reported_as_authentication_failure(synapse, run_harness):
    user_id = synapse.register("plugin-wrongpw", "pw")
    code, line = run_harness(synapse.url, user_id, "bad", "error", AUTHENTICATION_FAILED)
    assert (code, line.split()[0]) == (0, "OK"), line
    assert "password" in line.lower()


def test_unreachable_homeserver_is_a_network_error(run_harness):
    code, line = run_harness("http://127.0.0.1:1", "@someone:localhost", "pw", "error", NETWORK)
    assert (code, line.split()[0]) == (0, "OK"), line


def test_plain_http_to_a_remote_host_is_refused(run_harness):
    code, line = run_harness("http://matrix.example.org", "@someone:example.org", "pw", "error", INVALID_SETTINGS)
    assert (code, line.split()[0]) == (0, "OK"), line


def test_malformed_matrix_id(synapse, run_harness):
    code, line = run_harness(synapse.url, "@:localhost", "pw", "error", INVALID_USERNAME)
    assert (code, line.split()[0]) == (0, "OK"), line
