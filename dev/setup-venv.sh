#!/bin/sh
# Python dependencies for the embedded interpreter. --system-site-packages keeps
# Debian's python3-gi visible; the venv must be created with the same Python
# version that the host plugin embeds.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
python3 -m venv --system-site-packages "$root/.venv"
"$root/.venv/bin/pip" install --quiet -r "$root/requirements.txt" pytest pytest-timeout
"$root/.venv/bin/python" -c 'import nio, vodozemac; from importlib.metadata import version; print("nio", version("matrix-nio"), "vodozemac", version("vodozemac"))'
