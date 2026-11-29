#!/bin/sh
# Build, install into a throw-away profile and run the headless M0 harness.
# usage: dev/run-m0.sh [cycles]
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
profile=${PYMATRIX_PROFILE:-/tmp/pymatrix-profile}
cd "$root"
[ -d build ] || meson setup build --prefix "$profile" -Dplugin_dir=plugins
meson install -C build >/dev/null
# A stale accounts.xml makes libpurple restore the account before our protocol is loaded.
rm -f "$profile/accounts.xml" "$profile/blist.xml"
exec build/dev/m0-harness "$profile" "${1:-1}"
