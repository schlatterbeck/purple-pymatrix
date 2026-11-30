#!/bin/sh
# Installs matrix-js-sdk (the engine of Element Web) for the interoperability tests (needs Node >= 20).
set -eu
cd "$(dirname "$0")/jspeer"
npm install --no-audit --no-fund --loglevel=error
node -e 'import("matrix-js-sdk").then(m => console.log("matrix-js-sdk ok", typeof m.createClient))'
