#!/bin/sh
# Local Synapse for integration tests, in its own venv (not the plugin's).
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
python3 -m venv "$root/.venv-synapse"
"$root/.venv-synapse/bin/pip" install --quiet matrix-synapse
"$root/.venv-synapse/bin/python" -c "import synapse; print(\"synapse\", synapse.__version__)"
