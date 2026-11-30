#!/bin/sh
# Builds a Debian package of the plugin (no root needed): dist/purple-pymatrix_<version>_<arch>.deb
# The Python dependencies are downloaded with pip into the package, so this needs network access.
# The package is tied to the Python minor version it was built with (the host embeds that libpython).
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
arch=$(dpkg --print-architecture)
multiarch=$(dpkg-architecture -qDEB_HOST_MULTIARCH)
version=$(sed -n "s/.*version: '\([0-9][^']*\)'.*/\1/p" meson.build | head -1)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
stage="$work/stage"

meson setup "$work/build" --prefix /usr --buildtype release -Dplugin_dir="lib/$multiarch/purple-2" >/dev/null
DESTDIR="$stage" meson install -C "$work/build" >/dev/null
# Byte-code is built when the package is used, and a build directory must not leak into the package.
find "$stage" -name __pycache__ -prune -exec rm -rf {} +
find "$stage" -name '*.pyc' -delete

host="$stage/usr/lib/$multiarch/purple-2/pymatrix.so"
mkdir -p "$work/debian" "$stage/DEBIAN"
printf 'Source: purple-pymatrix\n\nPackage: purple-pymatrix\nArchitecture: any\n' > "$work/debian/control"
support="$stage/usr/lib/$multiarch/purple-2/pymatrix"
shlibs=$(cd "$work" && dpkg-shlibdeps -O -l"$support" -e"$host" -e"$support/libpurple-gi.so" 2>/dev/null | sed -n 's/^shlibs:Depends=//p')
[ -n "$shlibs" ] || { echo 'dpkg-shlibdeps found no dependencies' >&2; exit 1; }

installed_size=$(du -sk "$stage/usr" | cut -f1)
maintainer="$(git config user.name 2>/dev/null || echo purple-pymatrix) <$(git config user.email 2>/dev/null || echo noreply@localhost)>"
cat > "$stage/DEBIAN/control" <<CONTROL
Package: purple-pymatrix
Version: $version
Architecture: $arch
Maintainer: $maintainer
Installed-Size: $installed_size
Section: net
Priority: optional
Depends: $shlibs, python3-gi, gir1.2-glib-2.0
Recommends: pidgin
Description: Matrix protocol plugin for Pidgin 2 and Finch (libpurple 2)
 Text chat on Matrix: rooms as chats, direct conversations as IMs, invitations,
 end-to-end encryption with emoji verification of your own sessions, and sign-in
 with a password or with the browser (single sign-on). Written in Python on top
 of matrix-nio. No audio, video or calls.
CONTROL

mkdir -p "$root/dist"
out="$root/dist/purple-pymatrix_${version}_${arch}.deb"
dpkg-deb --root-owner-group --build "$stage" "$out" >/dev/null
echo "$out"
