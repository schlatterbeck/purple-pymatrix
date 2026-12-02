#!/bin/sh
# Everything CI does, runnable anywhere the build dependencies are installed (see .github/workflows/ci.yml):
#   dev/ci.sh unit   - the unit tests only (pure Python, no libpurple, no Synapse)
#   dev/ci.sh        - set up, build, and run all tests (Synapse integration tests, the plugin tests in the
#                      headless libpurple harness, and the matrix-js-sdk interoperability tests when npm exists)
#   COVERAGE=1       - run the tests under Debian's coverage (python3-coverage) and write coverage.json, which
#                      the CI workflow reports to the badge gist (push only)
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
[ -d .venv ] || dev/setup-venv.sh
if [ "${1:-}" = unit ]; then
    exec .venv/bin/python -m pytest tests/unit -q
fi
[ -d .venv-synapse ] || dev/setup-synapse.sh
if command -v npm >/dev/null 2>&1; then
    [ -d dev/jspeer/node_modules ] || dev/setup-jspeer.sh
else
    echo "npm not found: the matrix-js-sdk interoperability tests will be skipped" >&2
fi
[ -d build ] || meson setup build --prefix /tmp/pymatrix-profile -Dplugin_dir=plugins
ninja -C build
if [ "${COVERAGE:-0}" = 1 ]; then
    # coverage comes from the distribution (python3-coverage), visible through the venv's system site-packages.
    .venv/bin/python -m coverage erase
    set +e
    .venv/bin/python -m coverage run --source=src/purple_matrix -m pytest tests -q
    status=$?
    set -e
    .venv/bin/python -m coverage json
    exit "$status"
fi
exec .venv/bin/python -m pytest tests -q
