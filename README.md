# purple-pymatrix (Python)

[![ci](https://github.com/schlatterbeck/purple-pymatrix/actions/workflows/ci.yml/badge.svg)](https://github.com/schlatterbeck/purple-pymatrix/actions/workflows/ci.yml)
[![Coverage](https://img.shields.io/endpoint?url=https://gist.githubusercontent.com/schlatterbeck/c7732ab1e47f5ab730a2a5fd1dd7c1f5/raw/purple-pymatrix-coverage)](https://github.com/schlatterbeck/purple-pymatrix/actions/workflows/ci.yml)

A text-only [Matrix](https://matrix.org) client for **Pidgin 2** and **Finch** (libpurple 2.14), written in Python
(matrix-nio) and loaded through a small C host plugin that embeds CPython. Protocol id: `prpl-pymatrix`.

Features: sign-in with a password or in the browser (single sign-on),
rooms as chats, direct rooms as IMs, formatted text, typing, read
receipts, embedded images, topics, **end-to-end encryption** with emoji
verification of your own sessions, invitations, joining by ID or alias,
leaving, starting conversations, recent history, and survival of network
outages and suspend/resume. No avatars, no room creation, no audio,
video or calls.

This project is **completely vibe-coded** using Claude code and
Deepseek. Use at your own peril. That said: It is in daily use here.

The code is in the public domain, see LICENSE.

## Install

**Debian 13 (trixie) package.** `packaging/build-deb.sh` builds `dist/purple-pymatrix_<version>_<arch>.deb` (it
downloads the Python dependencies with pip, so it needs network access); install it with
`sudo apt install ./dist/purple-pymatrix_*.deb`. The package depends on the libpurple, Python 3.13 and python3-gi
packages of the distribution it was built on.

**From source** (any system with libpurple 2.14, Python ≥ 3.13 and PyGObject):

```
sudo apt install build-essential meson ninja-build pkg-config libpurple-dev libglib2.0-dev \
    libgirepository-2.0-dev gobject-introspection gir1.2-glib-2.0-dev python3-dev python3-pip python3-gi
meson setup build --prefix /usr -Dplugin_dir=lib/x86_64-linux-gnu/purple-2     # libpurple's plugin directory
ninja -C build && sudo meson install -C build
```

`meson install` also downloads the Python dependencies (`requirements.txt`) into
`<plugin_dir>/pymatrix/site-packages`; `-Dvendor_deps=false` skips that. For a private profile instead of the
system, use `dev/install.sh [profile-dir]` (default `/tmp/pymatrix-profile`) and `pidgin -c <profile-dir> -d`.

**Account:** add an account of type "Matrix (Python)". The username is your full Matrix ID (`@you:example.org`);
the homeserver is discovered from the domain (`.well-known`) unless you set its URL in the advanced options. Plain
HTTP is accepted for loopback only.

* **Password:** enter it as usual.
* **Single sign-on (SSO / OIDC):** leave the password **empty**. When the homeserver offers `m.login.sso`, the
  plugin opens the homeserver's sign-in page in your browser (a dialog also shows the address) and finishes the
  login when the browser returns to a loopback address (`http://127.0.0.1:<port>/`, open only while signing in).
  The homeserver must allow such a redirect; if it refuses it, use a password. Your Matrix ID may be a different
  one than you typed (the homeserver decides); the typed name is then only used to find the homeserver.
  The session is saved, so the browser is only needed again if it was ended.
* **Network problems:** short outages and a laptop waking up from suspend are survived silently (retries after
  2, 4, ... 60 seconds, a request that hung across a suspend is abandoned at once); after three minutes the
  account reports a connection error and Pidgin's own reconnect takes over.

## Rooms

* **Invitations** arrive as Pidgin's "Accept chat invitation?" dialog (also for private conversations). Declining
  refuses the invitation.
* **Join a room:** Buddies → Join a Chat…, "Room (alias or ID)": `#room:server` or `!id:server`. Rooms you are in
  are in the buddy list already.
* **Leave a room:** right-click the room (or the person) in the buddy list → *Leave Room* / *Leave Conversation*.
  Closing a window does **not** leave the room.
* **Start a conversation:** send a message to a Matrix ID (`@person:server`) with *Buddies → New Instant Message*.
  A private (encrypted, if the account has keys) room is created and the person is invited; they see your
  messages after they accept.
* **Attachments:** pictures are downloaded and shown inline, with a link to the file; other files
  (documents, audio, video) are links. Everything is saved under
  `<profile>/matrix/<account>/media/` (unencrypted, up to 100 MB per file) and downloaded only once. Attachments
  that are encrypted on the server (Element X and mobile clients upload pictures that way) are decrypted before
  they are saved. A file that cannot be fetched is shown with its `mxc://` address.
* **History:** a window shows the latest messages of the room when it opens (account option *Lines of history*,
  default 30, 0 turns it off). They are marked as delayed; messages that cannot be decrypted show as such.

## End-to-end encryption

Encrypted rooms work like any other room: messages are decrypted when they arrive and encrypted when sent.
Each room that is encrypted says so once in its conversation window.

* The session's keys live in `<profile>/matrix/<account>/keys` (mode 0700), protected by a random passphrase
  kept in the account's hidden settings next to the access token. Anyone who can read your Pidgin profile can
  read the keys, exactly as they can read a saved password.
* **Unverified sessions are not blocked.** Messages are sent to all sessions of the people in the room, verified
  or not (Element's "encrypt for all" behaviour). Nothing is ever sent unencrypted to an encrypted room; if it
  cannot be encrypted, you get an error line instead.
* A message that cannot be decrypted yet shows `[unable to decrypt]`. The client asks your other sessions for the
  key; when it arrives, the message is shown again as a delayed line (libpurple 2 cannot edit a shown line).

### Verifying this session

Verification is by emoji (SAS) with **another session of the same account**, in both directions:

* *From Pidgin:* Accounts → your Matrix account → **Verify this session...**; accept the request in the other
  session (for example Element); compare the seven emoji (or the three numbers) and answer in the dialog.
* *From the other session:* start the verification there; a dialog asks whether to accept.

A verified session can receive keys from your other sessions, so old messages become readable.
Element X can only *answer* verification requests, so start it from Pidgin.

### Limits

* **No cross-signing.** Other people's sessions and identities cannot be verified, and your own session does not
  get a cross-signing signature; verification only marks the session as trusted *locally* on both sides.
  Requests to verify somebody else are ignored.
* **No key backup.** Messages sent before this session existed stay unreadable unless another session of yours
  forwards the keys (needs the verification above). If you delete `<profile>/matrix/<account>/keys` the session
  loses its keys for good; log in again to get a new one.
* No QR-code verification; no secure secret storage.
* Interoperability is tested against matrix-js-sdk (the engine of Element Web), not against Element X itself.
  matrix-nio 0.26's emoji verification is incompatible with other clients; `matrix_backend/sas.py` corrects that.

## Tests and development

```
dev/setup-venv.sh && dev/setup-synapse.sh && dev/setup-jspeer.sh   # once (the last needs node/npm)
dev/ci.sh              # what CI does: build, then all tests;  dev/ci.sh unit  runs only the unit tests
COVERAGE=1 dev/ci.sh   # the same with line coverage (Debian's python3-coverage), writing coverage.json
.venv/bin/python -m pytest tests
# after setup with coverage:
.venv/bin/python -m coverage run --source=src/purple_matrix -m pytest tests
```

`COVERAGE=1 dev/ci.sh` and the `coverage run` above also leave `.coverage`, coverage.py's data file. Reports
from it, without rerunning the tests:

```
.venv/bin/python -m coverage report -m        # per file: statements, misses, missing line numbers
.venv/bin/python -m coverage html -d htmlcov  # line-by-line HTML, open htmlcov/index.html
```

`--include`/`--omit` restrict the paths, `--skip-covered` drops the 100% files, `--fail-under=90` turns the
report into a check. The [coverage.py documentation](https://coverage.readthedocs.io/) covers the rest (`json`,
`xml`, `annotate`, `combine` for parallel runs).

A local Synapse (with a mock CAS server as identity provider for the SSO tests) is started by the tests;
encryption tests use a matrix-js-sdk peer (`dev/jspeer`) and skip without it. `packaging/make-icons.sh`
regenerates the icons. See `plan.md` for the design, the decisions and the test inventory.
