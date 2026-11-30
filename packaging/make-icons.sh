#!/bin/sh
# Regenerates the protocol icons (a "[m]" on a green rounded square) with ImageMagick.
# Pidgin looks for <prefix>/share/pixmaps/pidgin/protocols/{16,22,48}/matrix.png.
set -eu
cd "$(dirname "$0")/icons"
for size in 16 22 48; do
    mkdir -p "$size"
    point=$((size * 5 / 8))
    radius=$((size / 6))
    convert -size "${size}x${size}" xc:none \
        -fill '#0dbd8b' -draw "roundrectangle 0,0 $((size - 1)),$((size - 1)) $radius,$radius" \
        -fill white -font DejaVu-Sans-Bold -pointsize "$point" -gravity center -annotate +0-1 'm' \
        "$size/matrix.png"
done
