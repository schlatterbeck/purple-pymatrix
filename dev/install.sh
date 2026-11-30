#!/bin/sh
# Build and install the plugin into a throw-away libpurple profile.
# usage: dev/install.sh [profile-dir]   (default: /tmp/pymatrix-profile)
# Then run e.g. `pidgin -c <profile-dir> -d` or build/dev/harness <profile-dir> ...
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
profile=${1:-${PYMATRIX_PROFILE:-/tmp/pymatrix-profile}}
cd "$root"
[ -d build ] || meson setup build --prefix "$profile" -Dplugin_dir=plugins
meson install -C build >/dev/null
# The Python dependencies are vendored next to the plugin by the install step (requirements.txt; PyGObject comes
# from the distribution, python3-gi). Remove <profile>/plugins/pymatrix/site-packages to force an upgrade.
echo "$profile"
