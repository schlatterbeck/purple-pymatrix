#!/bin/sh
# Meson install script: puts the Python dependencies next to the plugin.
# usage: vendor-deps.sh <python> <site-packages dir relative to the install prefix> <requirements file>
# A directory that already has content is left alone (remove it to upgrade).
set -eu
python=$1
target="${MESON_INSTALL_DESTDIR_PREFIX:?run by meson install}/$2"
if [ -d "$target" ] && [ -n "$(ls -A "$target")" ]; then
    exit 0
fi
"$python" -m pip install --quiet --disable-pip-version-check --target "$target" -r "$3" >&2
