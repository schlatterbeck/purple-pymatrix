# Matrix protocol plugin for libpurple 2 (Python / PyGObject)

Text-only Matrix client, delivered as a protocol plugin for **libpurple 2.14** (the version installed on this machine) so it works in Pidgin 2 and Finch. Status: **M0 (feasibility spike), M1 (login), M2 (sync, rooms, incoming text), M3 (sending), M4 (end-to-end encryption), M5 (room management, history) and M6 (SSO, outage handling, packaging, CI) done**, see §8.
Reference for behaviour and UX: `reference/element-x-android/` (shallow clone, git-ignored; commit `c8418f4`).
Secondary reference for libpurple-2 idioms (rooms ↔ chats, sync, invites): `matrix-org/purple-matrix` (C, unmaintained, no encryption). Read-only; clone on demand into `reference/`.

## 1. Goals and non-goals

**Goals**
- Log in to a Matrix homeserver from the Pidgin account dialog; rooms appear as chats, 1:1 rooms as IMs.
- Send and receive text: `m.text`, `m.notice`, `m.emote`; HTML `formatted_body` ↔ libpurple's HTML subset.
- Replies, edits, redactions, reactions (all rendered as text lines), typing (IMs), read receipts.
- Invites (accept/decline), join by alias/ID, leave, start a DM, room topic.
- End-to-end encryption (most Element X rooms are encrypted).
- Logic in Python; Python reaches libpurple through PyGObject (see §3.1).

**Non-goals (explicit)**
- Voice/video calls, voice messages, widgets, live location, polls, push, spaces UI, file transfer.
- Media upload. Incoming media (`m.image/file/audio/video`) is one text line: `[image] name.png (4.2 MB) mxc://<server>/<id>` (see decision 14).
- Presence (unreliable on Matrix; omitted in v1).
- Element X's own UI, onboarding, analytics, lock screen, etc.

## 2. Environment facts (verified on this machine)

| Fact | Consequence |
|---|---|
| `pidgin`/`libpurple0t64`/`libpurple-dev` **2.14.14**, Debian 13, Python 3.13.5, `python3-gi 3.50`, `python3-dev`, `gcc`, `pkg-config` present | Build C code and embed CPython 3.13 directly |
| libpurple 2 is plain C structs + function-pointer tables, **no GObject, no GIR/typelib**. Pidgin 3 (which has GIR) has no release date (Pidgin roadmap: milestone 3.0.0 undated, 60 of 164 tickets open) | PyGObject cannot talk to libpurple 2 directly. Needs a shim (§3.1) |
| No Python plugin loader exists in libpurple 2 (only Perl, Tcl, Mono) | We provide the loader ourselves, inside the plugin |
| `g-ir-scanner`, `meson`, `ninja` **not installed**; `sudo` needs a password | Prerequisite for the user: `apt install gobject-introspection libgirepository-2.0-dev meson ninja-build` (meson/ninja can alternatively come from `pip` in a venv) |
| `pip download matrix-nio` → `0.26.0` pure wheel; `vodozemac` → `cp313 manylinux x86_64` wheel; `python3-aiohttp 3.11` installed; `libolm` **not** installed | E2EE needs no system libolm (vodozemac backend). Python deps go in a venv / vendor dir |
| Pidgin/Finch run a GLib main loop (default `GMainContext`) | `GLib.idle_add` / `GLib.timeout_add` from PyGObject run on libpurple's loop |
| libpurple 2 protocol callbacks are **synchronous** (`send_im` returns an `int`, `login` returns `void` and reports progress via `purple_connection_*`) | No `GTask`-style completion; errors after the fact are shown as conversation system lines / connection errors |
| libpurple 2 messages have no ID; no edit/redact API | Edits, redactions, reactions become new lines (§5) |
| Protocol plugins are probed (and loaded) before `accounts.xml` is read in Pidgin; in a bare libpurple core the plugin search path must be set up before accounts load, otherwise the account is restored without presence/status types (seen in the M0 harness) | Harness uses a fresh profile; real Pidgin is unaffected (verified) |

## 3. Architecture

```
Pidgin/Finch (GLib main thread)
 └─ pymatrix.so  (C, "host plugin")  ── embeds CPython 3.13, exports purple_init_plugin,
    │                                    PurplePluginInfo, calls purple_matrix.plugin.load()/unload()
    └─ libpurple-gi.so + Pgi-1.0.typelib   ("shim": GObject façade over libpurple 2, introspectable;
        │                                    owns the PurplePluginProtocolInfo table → PgiProtocol vfuncs)
        └─ Python package purple_matrix   (imports gi.repository.Pgi, GLib, Gio)
            ├─ protocol / connection / conversation glue   (main thread only)
            ├─ Bridge: GLib main thread ⇄ asyncio thread
            └─ matrix_backend (no gi imports) ── matrix-nio (+ vodozemac) ── homeserver
```

### 3.1 How PyGObject reaches libpurple 2
PyGObject needs a GIR; libpurple 2 has none, and cannot be annotated reasonably (unannotated `GList*`, `GHashTable*`, `void *user_data`, callback struct tables Python cannot fill). So:
- **Shim library `Pgi`** (C, built with Meson + `g-ir-scanner` + `glib-mkenums`): a small, annotated GObject API covering only what we need. It is *our* API, designed for Python, not a 1:1 mirror of libpurple. Public headers contain GLib types only.
  - `PgiProtocol` (abstract, derivable): virtual methods `login(account)`, `close(connection)`, `send_im`, `join_chat(room)`, `chat_leave`, `chat_send` in M0; more (`send_typing`, `set_chat_topic`, `reject_chat`, …) are added per milestone. `pgi_prpl_*` trampolines in `PurplePluginProtocolInfo` dispatch to the Python subclass registered with `Pgi.set_protocol()`.
  - Wrappers `PgiAccount` (username, password, string get/set, bool get, `get_connection`) and `PgiConnection`: connection state/progress/errors; `got_im`, `got_joined_chat`, `got_chat_in`, `got_chat_left`; system lines (`im_write_system`, `chat_write_system`); chat topic, nick and user list (`chat_add_user/remove_user/rename_user`); buddy list (`blist_set_chat/remove_chat/prune_chats`, `blist_set_buddy/prune_buddies`); `got_join_chat_failed`, `notify_error`. Planned: `serv_got_chat_invite`, `serv_got_typing`, `purple_request_action` (invites, verification).
  - Planned: a signal for conversation-seen (`conversation-updated` / `PURPLE_CONV_UPDATE_UNSEEN`) for read receipts.
  - Object lifetime: **wrappers hold names, never libpurple pointers**, and re-resolve on every call (`purple_accounts_find`); a stale wrapper raises `GLib.Error`. Fallible methods use `GError` (no exceptions through vfuncs: vfuncs return plain values and Python catches/logs).
- **Host plugin** (`pymatrix.so`, ~190 lines): `purple_init_plugin`, `PurplePluginInfo` (`PURPLE_PLUGIN_PROTOCOL`, id `prpl-pymatrix`) whose `extra_info` is the protocol table owned by the shim; `g_module_make_resident` (CPython cannot be unloaded); `dlopen(libpython, RTLD_GLOBAL)` because libpurple loads plugins `RTLD_LOCAL` and Python extension modules need the libpython symbols; `PyConfig` with `parse_argv=0` and `install_signal_handlers=0` (Pidgin owns the signals); `PyEval_SaveThread()` after init so the GIL is free. Trampolines need no GIL handling: PyGObject's vfunc closures acquire it themselves.
- Account options (homeserver URL, device name, …) are registered from Python at load time via `Pgi.add_account_option_*`; the shim owns the `PurplePluginProtocolInfo`.
- PyGObject is also used directly for everything GLib/Gio: main-loop callbacks, timers, `Gio.Cancellable`, file/dir helpers.
- `cffi` on `libpurple.so` was the fallback; M0 showed it is unnecessary.

### 3.2 Matrix client library
Element X runs on **matrix-rust-sdk** (Kotlin UniFFI bindings, sliding sync, timeline, OIDC). Python options:

| Option | Pros | Cons |
|---|---|---|
| **matrix-nio 0.26** (asyncio/aiohttp, vodozemac E2EE) | pip-installable, typing/receipts/redactions/reactions/threads/SAS verification | No cross-signing, no key backup, no sliding sync (`/sync`), no OIDC |
| matrix-rust-sdk via UniFFI Python bindings | Same engine as Element X | No published package; own Rust build; large unstable FFI |

**Decision: matrix-nio**, behind a gi-free `matrix_backend` module with our own event dataclasses, so the engine can be swapped later. Accepted limits for v1: our device is unverified in Element X; history from before our device existed is undecryptable unless another device shares keys.

### 3.3 Concurrency
- libpurple 2 is not thread-safe; **every libpurple/Pgi call happens on the GLib main thread.**
- One asyncio loop in one dedicated thread for the whole plugin. `Bridge.to_main(fn, *args)` = `GLib.idle_add`; `Bridge.run(coro)` = `asyncio.run_coroutine_threadsafe`, with the future resolved back on the main thread.
- Callbacks from libpurple are synchronous: `send_im` returns `1` once the message is queued in the asyncio thread (local echo is handled by libpurple); a later failure is written as a system line in the conversation (`PURPLE_MESSAGE_ERROR`).
- `close(connection)` must stop sync, flush the nio store and join its work before returning; bounded wait to avoid freezing the UI on shutdown.

### 3.4 Runtime dependencies
`matrix-nio[e2e]` (→ `vodozemac`, `aiohttp`, …) is vendored into `<plugin_dir>/pymatrix/site-packages` with `pip install --target` (`dev/install.sh`; ~17 s, 44 MB); the host prepends that directory to `sys.path`. Only PyGObject (`python3-gi`) is taken from the distribution, and the embedded interpreter is the distribution's Python 3.13, so the vendored binary wheels must match that version.

## 4. libpurple 2 ↔ Matrix mapping

| libpurple 2 | Matrix / our behaviour |
|---|---|
| Account: username, password, options | `@user:server` or localpart (+ homeserver option, `.well-known` discovery); password may be blank (`OPT_PROTO_PASSWORD_OPTIONAL`) when an access token is stored |
| `login` / `close`; `purple_connection_set_state` / `…_error_reason` | Password login or token restore → start sync → CONNECTED after first sync; errors mapped to libpurple error reasons (bad credentials, network, unsupported server) |
| Joined room | `PurpleChat` in the buddy list (group "Matrix", alias = room name, component `room` = room id) + chat conversation named by the room id, opened on first message or by joining from the list; closing the window keeps the room joined |
| 1:1 room (`m.direct`, or unnamed with 2 people) | IM with the other user's MXID; the person is added to the buddy list with the server name as alias; several direct rooms with one person: the most recently active is the IM, the rest are chats |
| `chat_info` / `chat_info_defaults` / `join_chat(components)` / `get_chat_name` | Component `room` = alias or room ID; joins via `/join` |
| `serv_got_chat_invite` + `reject_chat` | Room invites; Pidgin's invite dialog accepts/declines |
| `chat_send` / `send_im` / `send_typing` | `m.room.message` (one txn id each; our own echo recognised by `unsigned.transaction_id`); `/me` → `m.emote`; typing only for IMs (libpurple 2 has no chat typing) |
| Chat user list (`purple_conv_chat_add_user`) | Joined members only (nio keeps invited users too); lazy-loaded, completed on open for rooms up to 500 members; power level ≥ 50 → operator badge |
| `OPT_PROTO_CHAT_TOPIC` / `set_chat_topic` | `m.room.topic`, both directions |
| Message with `PURPLE_MESSAGE_DELAYED` + timestamp | Back-pagination / catch-up messages |
| `PURPLE_MESSAGE_SYSTEM` | Join/leave/rename/topic/encryption notices, edit/redaction/reaction lines |
| `purple_markup_html_to_xhtml`, `purple_markup_strip_html` | Outbound (M3): libpurple HTML → `body` (stripped) + `formatted_body` (XHTML subset). Inbound (M2): sanitising HTML → `<b> <i> <u> <s> <a href> <br>` plus escaped text; everything else is flattened |
| Access token | Account setting (stored in `accounts.xml` like libpurple stores passwords; keyring plugins can protect it). nio store in `purple_user_dir()/matrix/<account>/` |
| Read receipts | `m.read` for the newest message of somebody else when Pidgin reports the conversation as seen (`conversation-updated` / UNSEEN with `unseen-count` 0), see decision 19 |

## 5. Message-lifecycle semantics without message IDs

libpurple 2 cannot update a displayed message. Decisions:

| Matrix event | Shown as |
|---|---|
| Edit (`m.replace`) | New line `✎ <author> (edit): <new text>`; the original remains. Own edits not offered (no UI) |
| Redaction | System line `<author> deleted a message` (with a short quote if the original is cached) |
| Reaction | Optional (account option, default on): system line `<user> reacted 👍 to "<quote>"` |
| Reply | Reply fallback stripped; shown as `↪ <quoted author>: <≤80-char quote>` above the body |
| Unsupported type (poll, location, call, sticker, …) | `[unsupported: <type>] <body fallback>` |
| Undecryptable event | `[unable to decrypt]`; may be re-displayed as a delayed message when keys arrive |

Element X's `libraries/eventformatter/` is the reference for the wording of state-event lines.

## 6. Element X as behavioural reference

Consult, don't port: Kotlin/Compose code is not reusable.

| Concern | Look at |
|---|---|
| Login flow, homeserver discovery, error codes | `libraries/matrix/api/.../auth/`, `features/login/impl/` |
| Sync lifecycle | `libraries/matrix/api/.../sync/` |
| Room list, DM detection, summaries | `libraries/matrix/api/.../roomlist/`, `features/home/` |
| Timeline items, edits, replies, redactions, local echo | `libraries/matrix/api/.../timeline/`, `features/messages/` |
| Membership, power levels, invites | `.../room/`, `features/invite/`, `features/joinroom/`, `features/roomdetails/` |
| Start chat | `features/startchat/` |
| State events as text | `libraries/eventformatter/` |
| HTML subset in `formatted_body` | `libraries/htmlrenderer/` |
| Encryption, verification | `libraries/matrix/api/.../encryption/`, `.../verification/`, `features/verifysession/` |

## 7. Repository layout

```
plan.md  README.md  pyproject.toml  requirements.txt  meson.build  meson_options.txt  .gitignore
.github/workflows/ci.yml         # unit job + full job (Debian 13 container: dev/ci.sh, then the .deb)
bugreports/                      # matrix-nio defects this client works around, where the workarounds are
packaging/                       # build-deb.sh, vendor-deps.sh (meson install step), make-icons.sh, icons/{16,22,48}/matrix.png
reference/                       # git-ignored reference clones
host/
  pymatrix.c                     # purple_init_plugin, PurplePluginInfo, embedded CPython; calls purple_matrix.plugin.load()/unload()
  meson.build
shim/                            # libpurple-gi.so + Pgi-1.0.typelib
  pgi.h pgi-types.h pgi-account.[ch] pgi-connection.[ch] pgi-protocol.[ch] pgi-util.[ch]   # public API, GLib types only
  pgi-prpl.c                     # PurplePluginProtocolInfo table: libpurple callback -> Python vfunc
  pgi-private.h                  # the only header that mixes libpurple and Pgi types
  meson.build                    # glib-mkenums, g-ir-scanner, typelib
src/purple_matrix/
  plugin.py  protocol.py  connection.py  bridge.py  log.py
  verification_ui.py             # verification dialogs (purple_request_action) and notices
  conversation.py                # RoomManager: rooms -> chats/IMs/buddy list (main thread)
  matrix_backend/                # NO gi imports; wraps nio
    errors.py  session.py  sso.py  # login (password, saved session, SSO) / restore, error mapping; loopback receiver of the SSO login token
    retry.py                     # backoff while offline, abandoning requests after a resume from suspend
    events.py  rooms.py  sync.py  actions.py   # events to the libpurple side, room snapshots and layout, sync loop + state store (also key housekeeping), sending/typing/receipts/topic
    verification.py  sas.py      # session verification (request/ready/start/.../done) and nio's SAS corrected for interoperability
  render/                        # NO gi imports
    html.py  inbound.py  outbound.py   # formatted_body sanitiser; Matrix events -> lines; libpurple HTML -> body + formatted_body
tests/
  unit/                          # no libpurple: sanitiser, renderer, layout, session against a fake homeserver, retry/backoff
  integration/                   # conftest.py (local Synapse), session/sync tests, plugin tests through the harness
dev/
  harness.c                      # headless libpurple 2 client with scenarios; built by meson, not installed
  setup-jspeer.sh  jspeer/       # matrix-js-sdk (Element Web's engine) as an independent test peer: peer.mjs speaks JSON lines
  install.sh                     # meson install into a profile (the install step also vendors the Python dependencies)
  ci.sh                          # what CI does: set up, build, run the tests (`unit` = unit tests only)
  setup-venv.sh                  # .venv (--system-site-packages) + requirements.txt + pytest for running the tests
  setup-synapse.sh               # .venv-synapse with a local Synapse for the integration tests
```
Installed layout: `<plugin_dir>/pymatrix.so` (host) and `<plugin_dir>/pymatrix/{libpurple-gi.so, Pgi-1.0.typelib, python/purple_matrix/, site-packages/}`; the host's RUNPATH is `$ORIGIN/pymatrix`, and it sets `GI_TYPELIB_PATH` and prepends to `sys.path` (first wins): `$PYMATRIX_PYTHONPATH` (development), `pymatrix/python`, `pymatrix/site-packages`. Support files live in a subdirectory because libpurple would otherwise probe `libpurple-gi.so` as a plugin.

Dev loop: `dev/install.sh [profile]` (Meson build + install + vendored dependencies), then `pidgin -c <profile> -d`, or `.venv/bin/python -m pytest tests`. Never the system plugin dir.

## 8. Milestones

Each milestone ends with something runnable and an acceptance check.

### M0 — Feasibility spike (go/no-go) — **DONE, result: go**

| Item | Result |
|---|---|
| 1. Prerequisites, Meson build for `host/` + `shim/` | Done. `meson setup build --prefix=<profile> -Dplugin_dir=plugins`; `dev/install.sh` builds and installs (M0's `run-m0.sh` and `m0-harness.c` became `dev/harness.c` in M1) |
| 2. Hello plugin | Pidgin 2.14.14 (isolated profile, under Xvfb): plugin probed and loaded, Python side logs `pymatrix: loaded`, a stored account is restored and `login` reaches Python with the `homeserver` option value. The harness checks that the two account options registered from Python are present in the protocol info. **Not verified:** Finch (not installed here), the protocol being selectable in the Add-Account dialog by eye (no GUI interaction) |
| 3. Echo protocol | Headless harness: 20 × (connect → IM echo → chat join → chat echo → disconnect), then plugin unload and `purple_core_quit`, exit 0. The path is Pidgin callback → shim trampoline → Python vfunc → asyncio thread → `Bridge.to_main` → `Pgi.Connection.got_*`. No warnings from our code (the remaining GLib criticals come from the system `libtelegram-tdlib` plugin) |
| 4a. Shim vs `cffi` | Shim works: `class MatrixProtocol(Pgi.Protocol)` with `do_*` vfuncs, registered flags/enums, `GError` → `GLib.Error`. `cffi` not needed |
| 4b. Dependencies in the embedded interpreter | `nio 0.26.0` + `vodozemac 0.10.0` import under the embedded 3.13 and create an Olm account (native Rust extension runs). Production layout decided in M1: vendored with `pip install --target <plugin_dir>/pymatrix/site-packages` (decision 10) |
| 4c. Wrapper lifetime | Wrappers hold names only and re-resolve through `purple_accounts_find()` on every call; a stale wrapper raises `GLib.Error` (`PGI_ERROR_NO_ACCOUNT`/`NOT_CONNECTED`). The Python side drops late callbacks for closed connections. A deliberate "late delivery after close" test is not in the harness yet |
| 4d. Read receipts via `conversation-updated`/UNSEEN | Not tested (needs a UI with conversation windows); moved to M3 |

Also learned in M0: see risk table (PyGObject log handler, icon) and decision 7 (protocol id).

**Acceptance:** echo protocol works end to end in Pidgin 2 and survives connect/disconnect ×20 and clean shutdown — met in the headless harness; Pidgin 2 itself was smoke-tested for load + login dispatch. Finch remains unchecked.

### M1 — Account and login — **DONE**

Behaviour:
- **Account:** Matrix ID in the username field (`@alice:example.org`, `alice:example.org`, or a plain localpart plus homeserver URL), password (optional once a session is saved), account options "Homeserver URL (empty: from the user ID)" and "Device name".
- **Homeserver:** the option wins; otherwise `https://<server>/.well-known/matrix/client`, falling back to the saved homeserver, then `https://<server>`. Plain HTTP only for loopback (decision 9).
- **Login:** `GET /login` must offer `m.login.password` (else `AUTHENTICATION_IMPOSSIBLE`; SSO-only servers are M6); `POST /login` with the device name, re-using the device id of a previously saved session.
- **Saved session:** `matrix_{user_id,device_id,access_token,homeserver,session_key}` account settings. Checked with `whoami` on connect; a rejected token falls back to the password on the same device; a network error never discards it. `session_key` = username + homeserver option, mismatch ⇒ ignored.
- **Errors → libpurple reasons:** `M_FORBIDDEN`/unknown user/deactivated/locked → authentication failed ("Wrong user name or password."); `M_LIMIT_EXCEEDED` → network (temporary, with the retry time; nio's own retry is disabled so libpurple's reconnect backoff applies); connection/timeout → network; TLS → encryption; bad URL, plain HTTP, localpart without server → invalid settings; malformed ID → invalid username; non-Matrix answer → network; anything else → other.
- **Progress:** "Looking up the homeserver", "Checking the saved session", "Checking login methods", "Logging in".
- `CONNECTED` is reported right after login (there is no sync yet; M2 moves it behind the first sync). Disconnecting does not log out. The echo spike is gone.

Verification (all run after the last code change): `pytest tests` → **45 passed** in ~23 s:
- 34 unit tests (`tests/unit/test_session.py`) against an in-process fake homeserver: username/URL parsing, password login, wrong password, rate limit, SSO-only, unreachable, saved token reused / rejected / foreign / network error, well-known discovery and its fallback.
- 5 session tests against a real Synapse 1.166.0 (login creates exactly one device, saved session reused without a new device, revoked session re-logs in on the same device, wrong password, unknown user).
- 6 plugin tests through the headless libpurple harness → host → Pgi → Python → Synapse: login saves the session; reconnect **without password** succeeds through the saved token and creates no second device; wrong password → reason 2 with a clear message; unreachable → reason 0; plain HTTP to a remote host → reason 7; malformed ID → reason 1.
- Real Pidgin 2.14.14 under Xvfb against Synapse: connects ("connected as … (device …)"), exactly one device, `accounts.xml` mode `0600` containing the five `matrix_*` settings, plugin unloads cleanly on SIGTERM.

Not covered: Finch; TLS failure and `.well-known` over real TLS (see risks); the account dialog by eye.

### M2 — Sync, rooms, incoming text — **DONE**

Behaviour:
- **Sync:** one `/sync` loop per account on the asyncio thread; the first sync of a connection uses `full_state=true` (room names/members of rooms that did not change are otherwise unknown) with a filter of 50 timeline events per room, lazy-loaded members and no presence; later syncs long-poll (30 s). `CONNECTED` is reported after the first batch was shown. A sync failure is reported as a temporary network error so libpurple reconnects (a revoked session logs in again with the saved password).
- **Rooms:** `RoomState` snapshots (name, topic, alias, members with power levels, direct-ness, encryption) from nio's room state. Direct = listed in `m.direct` (fetched at connect, updated from sync) or an unnamed room of exactly two people. One direct room per person is an IM (most recently active wins), everything else a chat; stale buddy list chats/buddies of earlier sessions are pruned after the first sync.
- **Conversations:** a chat is opened (conversation name = room id, title = the buddy list alias = room name) when a message arrives or the user joins it from the buddy list; topic, own nick and user list (operator badge from power level 50) are set on open and kept current; the full member list is fetched for open rooms of up to 500 members. Joining a room that is not in the account is handled by M5.
- **Messages:** `m.text/notice/emote` (`/me`), sanitised HTML (`b i u s a br` only; lists, quotes, headings and code flattened to text), reply quotes `↪ Name: snippet`, edits `✎ Name (edit): …`, redactions `Name deleted a message: “…”`, reactions (account option "Show reactions"), media/location/sticker/unsupported placeholders, `[unable to decrypt]`, state lines worded as in Element X (name, topic, invites, kicks, bans, display names, encryption). Joins/leaves of chat members update the user list instead of writing lines; in IMs they are lines. Messages written by this account from another device show as sent by us (`SEND | REMOTE_SEND`).

Verification (after the last code change): `pytest tests` → **125 passed** in ~52 s:
- 65 new unit tests (sanitiser, renderer, layout).
- 11 sync-loop tests against Synapse: first sync lists rooms without history, live messages (author, escaping, own messages from a second device), **restart delivers exactly what was missed, flagged delayed, and nothing twice**, token of another device ignored, rejected token = fresh start, direct rooms by account data and by shape, name/topic/member changes, edits/redactions/reactions/media in order, reactions off, lazy-loaded members completed on request (needs a 60-message room: Synapse sends heroes and the timeline's joins), leaving a room.
- 4 plugin tests through the harness: buddy list entries (chat alias, IM buddy name), conversation titles, message flags and text, topic and user list, `join` of a known and an unknown room, edit/reaction system lines, own messages from another device, restart without loss or repeat.
- Real Pidgin 2.14.14 under Xvfb against Synapse, screenshot reviewed: tab "Lunch club" with topic "tacos on friday", user list, `bob:` messages with timestamps, bold text and a link, the edit and the reaction as system lines; second tab "bob" for the direct room.

Not covered: Finch; encrypted rooms (M4); invites and joining new rooms (M5); real-homeserver and TLS behaviour.

### M3 — Sending — **DONE**

Behaviour:
- **Messages:** libpurple's HTML becomes `body` (plain text, links as `text (url)`) plus a sanitised `formatted_body` (`b i u del a br`) only if there is formatting or a link; `/me text` becomes `m.emote`. IMs go to the direct room of that person, chats to their room; one transaction id per message; short rate limits (≤ 10 s, twice) are waited out, longer ones and every other failure end as an error line. A room is never sent to in clear text when it is encrypted (M4 encrypts), when we are no longer in it, or (IMs) when there is no direct room yet.
- **Echo:** chat messages are echoed locally by the plugin, IMs by libpurple; our own events coming back from the server are recognised by their transaction id and not shown again (decisions 16, 17).
- **Own name:** the connection's display name is set from the profile, so our messages are labelled with our name instead of the Matrix ID.
- **Typing:** IM typing goes out as `m.typing` (30 s, refreshed by libpurple) and comes in as libpurple typing notices; chats have none in libpurple 2.
- **Read receipts:** see decision 19. **Topic:** the chat's topic field calls `set_chat_topic`; the change comes back through sync as the usual state line; a missing permission is an error line.

Verification (after the last code change): `pytest tests` → **160 passed** in ~85 s:
- 23 new unit tests (outbound conversion, actions against a fake homeserver).
- 8 backend tests against Synapse: formatted/plain/emote content as received by the peer, 25 concurrent sends arrive in order, missing permission, encrypted room refused (nothing sent), unknown room, topic + typing + read receipt reach the peer, own sends are not echoed back into the sync output, incoming typing reported (and our own never).
- 4 new plugin tests through the headless libpurple core: messages typed into a chat and an IM reach the rooms with the right content, exactly once on both sides (one local line each, none after the server echo); permission, encryption and unknown-person failures show as error lines and nothing is sent; typing both ways; a read receipt only after "seen", not after "unseen"; topic changes and their refusal.
- Real Pidgin 2.14.14 under Xvfb with the Marco window manager and synthetic X input (XTest): typing into the group chat and into the direct tab sends the messages (the peer received exactly them); focusing the window and selecting the tab made Pidgin report `unseen=0` and the plugin sent read receipts (the peer saw them); screenshot reviewed: our own messages are labelled `alice`, shown once.

Not covered: Finch; typing Pidgin's rich-text formatting with the mouse (bold etc. is covered at the conversion level only); reconnect while a message is in flight; real-homeserver behaviour; starting a conversation with a new person (M5).

### M4 — End-to-end encryption — **DONE**
Behaviour:
- **Store:** nio's store in `<purple user dir>/matrix/<account>/keys` (0700), passphrase = random per-account `matrix_pickle_key` in the hidden account settings (decision 21). The same device id is reused across restarts (login restores the saved session).
- **Reading:** Megolm decryption in the sync loop; device keys are uploaded, queried and claimed and to-device messages are sent between syncs (`SyncLoop._housekeeping`, what `sync_forever` does). A message without a key shows `[unable to decrypt]`, is remembered (500 at most) and the key is requested from our other sessions; when a `m.room_key` or `m.forwarded_room_key` arrives it is shown again as a delayed line.
- **Sending:** `room_send(..., ignore_unverified_devices=True)` (decision 22). nio fetches members, queries keys and shares the session itself. If encryption is impossible the message ends as an error line; clear text is never sent. A store-less account (`olm is None`) still refuses encrypted rooms.
- **Notice:** one system line per room and run: "Messages in this room are end-to-end encrypted." (chat: when it opens; IM: before the first line shown or sent).
- **Verification (SAS, emoji, same account only; decision 23):** Accounts menu entry "Verify this session..." (`pgi_add_action`) or a request from another session. `matrix_backend/verification.py` runs request → ready → start → accept → key → mac → done in both roles; `verification_ui.py` shows two-button `purple_request_action` dialogs (new `pgi-request.c`: choice dialogs with a callback, closed when the account disconnects) and `notify_info/error` messages. Pending requests time out after 5 minutes. Requests from other users are ignored.
- **Key sharing:** nio answers requests of our *own* sessions; unverified ones wait and are served once verified. Other people's key requests are never answered (nio's behaviour; decision 24).
- **nio fixes** (`matrix_backend/sas.py`, found by interop tests and a user's FluffyChat; otherwise nothing but nio↔nio verifies): hex instead of base64 commitment, emoji derived from vodozemac's indices as if raw bytes, legacy MAC computed with the wrong base64 (`hkdf-hmac-sha256.v2` is now offered first), unknown `ed25519` ids tolerated (master key); **verification messages that arrive Olm-encrypted were thrown away** (the Dart SDK of FluffyChat sends all of them that way, so after our request nothing was ever seen: "waiting for partner to accept" forever) — they are now handed on like plain ones (found after M6, on a real phone). Also found: nio raises when asked to continue a key share that is not waiting; the loop only continues the waiting ones.

Verification (after the last code change): `pytest tests` → **173 passed** in ~125 s (160 before; 7 backend + 6 plugin tests are new; the M3 plugin test for the encryption refusal now covers the remaining failures only)
- Backend tests against Synapse with **matrix-js-sdk (Rust crypto, Element Web's engine) as the peer**: encrypted messages both ways (plain and formatted, bursts), SAS in both roles with emoji and decimals equal on both sides and both devices trusted afterwards, a mismatch cancelling both sides, declining, requests of other users ignored, and a message without a key shown late after our other session verified and forwarded it (nio ↔ nio, the only peer that can be made to withhold keys).
- Plugin tests through the headless libpurple core (dialogs answered via the harness `answer`/`action` commands): an encrypted IM and an encrypted chat both ways, the notice, verification started from the menu and from the other session, a mismatch reported as an error notice, keys surviving a restart (a message sent while the client was off is read, same device).
- Not covered: **Element X itself** (not available here; Element Web's engine is the same Rust crypto), Finch, cross-signing, key backup, real homeservers, a second SAS while one is running, very large rooms (key sharing latency).

### M5 — Room management and history — **DONE**

Behaviour:
- **Invitations:** the sync's `rooms.invite` becomes an `Invite` event and libpurple's own "Accept chat invitation?" dialog (`serv_got_chat_invite`). Accept → `join_chat` → join, the chat opens as soon as sync reports the room; decline (or closing the dialog) → `reject_chat` → leave + forget. An invitation to an unnamed room is offered as "a private conversation" and, when accepted, filed in `m.direct` so that it is an IM (decision 26).
- **Join by alias or ID:** the "Join a Chat" dialog (field "Room (alias or ID)") and buddy-list entries; a room we are in just opens, `#alias:server` and `!id` are joined on the server, anything else is explained in an error dialog; failures (not found, not allowed) are reported and libpurple is told the join failed.
- **Leave:** buddy-list context menu entries "Leave Room" (chats) and "Leave Conversation" (people) with a confirmation dialog; the room is left and forgotten, the sync's `rooms.leave` closes the window and removes the entry (and the person from the buddy list). Closing a window still only detaches it (decision 13).
- **New conversations:** `send_im` to a Matrix ID without a direct room creates one (`trusted_private_chat`, `is_direct`, encrypted when the account has keys), files it in `m.direct`, waits until our sync knows the room *and the invitee in it* (otherwise the first message would not be encrypted for them), then sends; messages typed meanwhile are queued in order; a notice says the person has been invited. Something that is not a Matrix ID is refused with an error line. Create-room (not a direct one) is **not implemented** (it needs an input dialog; the plan said "if cheap").
- **History:** when a chat opens (or an IM conversation is created), the newest `history_lines` (account option, default 30, 0 = off) messages are fetched with `/messages` (message/encrypted/sticker events only, edits skipped, a few pages if needed) and shown as `DELAYED` lines with their original times, decrypted where we have the keys. Live lines that arrive meanwhile are held back and shown after them, nothing is shown twice (event ids), and history is rendered with its own quote cache so that old text never replaces an edit. An IM loads its history each time its window is created (the shim's `conversation-deleted` signal resets it).
- Fixes found on the way: **the buddy list was doubled after every restart** (libpurple finds saved chats only while the account is connected; the shim now looks the saved chats up itself — a bug since M2); **dialog buttons**: real Pidgin passes its own reversed button numbering to the callback but calls the right callback, so the shim now uses one callback per button (this would have swapped "They match"/"They don't match" in M4); a message to a person who just joined or was just invited is now encrypted for them (keys are queried before sending).

Verification (after the last code change): `pytest tests` → **187 passed** in ~165 s (173 before)
- Backend against Synapse (5 + 1 tests): invitation contents (direct/named, live and at connect), join by alias/ID/accepting, errors (forbidden, unknown alias), leave and decline (the peer sees it), starting a direct conversation (room known with the invitee, `m.direct`, first message, the peer is invited), history (newest N, oldest first, edits and reactions skipped, delayed, event ids), encrypted history (readable where keys exist, placeholder otherwise).
- Plugin tests through the headless core (8 tests): invitation dialog → accept → chat → message → leave from the menu; decline; direct invitation becomes an IM; join by alias, unknown alias, a room name; leave with confirm/cancel; first message to a new person with a js-sdk peer (one encrypted room, in order, later messages in the same room, the answer arrives); a non-ID refused; history in a chat and an IM, no duplicates with live lines. The existing restart test now also checks that the saved buddy list is not doubled and the order of history and live lines.
- **Real Pidgin 2.14 under Xvfb + Marco + XTest (not repeatable in the suite):** the invitation dialogs appear and Accept opens the chat with history; the chat's context menu has "Leave Room"; the confirmation dialog shows; Leave leaves (checked in the Synapse log) and the entry disappears; this is how the button-numbering bug and the doubled buddy list were found.
- Not covered: Finch; create room; leaving a room as its last member; invitations from remote servers (federation); rate limits during history loading; very large histories; history for rooms where our member list is huge.

### M6 — Polish and release — **DONE** (except avatars, which the plan called optional)

Behaviour:
- **SSO / OIDC:** with an empty password and a homeserver that offers `m.login.sso`, `MatrixSession` starts a loopback listener (`127.0.0.1`, random port, only while signing in; `matrix_backend/sso.py`), has libpurple open `<homeserver>/_matrix/client/v3/login/sso/redirect?redirectUrl=<loopback>` in the browser (`purple_notify_uri`) and logs in with the returned `loginToken` as `m.login.token`. A dialog ("Sign in with your browser") shows the address and offers "Open it again" and "Cancel"; it closes when the login is done; 5 minutes without a browser answer end in an authentication error. The session is saved like a password session. A password for a server that has no password login says to leave the password empty if it offers SSO (decision 31).
- **Outages and suspend (`matrix_backend/retry.py`):** a failed `/sync` (network error, 429, 5xx or an answer that is no JSON) is retried after 2, 4, ... 60 s; after 3 minutes of failures the error reaches libpurple (connection error, Pidgin/Finch reconnect with their own backoff). A watcher compares the wall clock with the monotonic clock (which stops while a Linux machine sleeps): a jump of more than 20 s abandons the request in flight and tries again at once. Key housekeeping that fails on the network is repeated after the next sync. The first sync of a connection fails fast, as before. A `/sync` that says the token is invalid (logged out elsewhere) is now an authentication error instead of an endless "network" reconnect.
- **Icons:** `matrix.png` in 16/22/48 px (a green square with an "m", made by `packaging/make-icons.sh`) installed to `share/pixmaps/pidgin/protocols/`, so Pidgin stops logging a pixbuf error.
- **Packaging:** `meson install` installs the host plugin, the shim, the Python package and icons; an install step (`packaging/vendor-deps.sh`, option `vendor_deps`) pip-installs `requirements.txt` (nio pinned to 0.26.0 because `sas.py` depends on it) into `<plugin_dir>/pymatrix/site-packages` (skipped when that directory has content). `packaging/build-deb.sh` builds `dist/purple-pymatrix_0.7.1_amd64.deb` without root (staging with `DESTDIR`, dependencies from `dpkg-shlibdeps` plus `python3-gi`, `gir1.2-glib-2.0`; it is tied to the libpython it was built against).
- **Coverage:** the tests run under Debian's `python3-coverage` (`COVERAGE=1 dev/ci.sh`); on a push to `master` the workflow reads the percentage from `coverage.json` and writes a shields.io badge (`purple-pymatrix-coverage`) into a gist with `schneegans/dynamic-badges-action`; pushes to other branches and pull requests run the tests without reporting. **CI:** (fixed after the first run: Debian's `libglib2.0-dev` only *suggests* `gir1.2-glib-2.0-dev`, and the Pgi typelib build needs the GIR of GObject; the workflow installs it now and `meson setup` warns when it is missing) `dev/ci.sh` (also `unit`) and `.github/workflows/ci.yml` (unit job; full job in a `debian:trixie` container running `dev/ci.sh` and the package build). "Glue tests" are the plugin tests through the headless harness: they exercise `protocol/connection/conversation` and the shim against the real libpurple, which a fake of the Pgi API would only imitate (§9).
- **Not done:** avatars (no media download, no buddy icons); the GitHub workflow has never run (no runner here).

Verification (after the last code change): `pytest tests` → **201 passed** in ~175 s (187 before):
- 6 unit tests for backoff, giving up, other errors not retried, responses meaning "try again", a resume from suspend abandoning a hung request, an undisturbed normal request.
- 2 Synapse tests through a TCP proxy that is cut and restored: the sync loop survives an outage and delivers what was sent meanwhile; an outage longer than the limit ends in a `NETWORK` error.
- 4 SSO tests against Synapse with a **mock CAS server as identity provider** (the test plays the browser: redirect → provider → Synapse → loopback with `loginToken`): sign-in creates a user and device, the saved session then needs no browser, a sign-in nobody finishes times out, no password and no way to show a page says so, a password for an SSO-only server points to the browser.
- 2 plugin tests through the headless core: SSO sign-in (the harness prints the address, the test plays the browser, the dialog closes, the restart needs no browser) and "Open it again" / "Cancel".
- By hand: `packaging/build-deb.sh`, `dpkg-deb -I/-c` on the result, then the files of the extracted package (nothing else) used by the harness to log in: OK.
- Not covered: real OIDC providers and Matrix Authentication Service (a mock CAS behind Synapse speaks the same client protocol, but servers differ in which redirect URLs they accept); real suspend/resume (simulated with clocks); Finch; the GitHub workflow.

## 9. Testing
- **Unit (no libpurple):** HTML sanitiser (subset, flattening, injection attempts), inbound renderer (table-driven over raw event dicts: messages, replies, edits, redactions, reactions, media, membership wording), outbound converter (formatting, `/me`, links, unsafe markup), room layout, room actions against a fake homeserver (rate-limit retries with one transaction id, long limits, unreachable server, server errors); `matrix_backend` against a fake homeserver. `pytest`.
- **Glue:** `protocol/connection/conversation` are exercised end to end by the plugin tests through the headless harness (below), against the real libpurple core; that is what covers the real typelib, the GObject signals and Pidgin's behaviour.
- **Glue unit tests (fake Pgi)** (`tests/unit/conftest.py`, `tests/unit/fakes.py`): the seven libpurple-facing modules (`bridge`, `connection`, `conversation`, `log`, `plugin`, `protocol`, `verification_ui`) are tested without libpurple by replacing `gi.repository.Pgi`/`GLib` with recording fakes before they are imported (the Pgi typelib only exists inside the built host plugin): `GLib.idle_add` runs the callback inline, the `Pgi` constants are IntEnums so flag arithmetic matches, `Pgi.debug` records the log calls. `FakeAccount`/`FakeConnection` record every libpurple call and can raise on demand; `FakeBridge` either closes the scheduled coroutine (the test completes the future itself, e.g. with `SendError` or `CancelledError`) or drives it synchronously, so action-plus-callback paths are deterministic. The substitution is confined to `tests/unit` (the integration tests never import the glue in-process; the harness is a subprocess). `pytest tests/unit` covers those modules at 95% of 990 statements in ~1.5 s; `_run`'s success path, `Bridge.stop` timeouts and a few generic `except` branches need the real stack and stay with the plugin tests.
- **Headless libpurple harness** (`dev/harness.c`): a real libpurple 2 core without UI on a GLib loop that loads the installed plugin and drives it through the real `PurplePluginProtocolInfo` path; one scenario per invocation (`login`, `reconnect`, `error <reason>`, and `listen`, which stays connected, prints every conversation line libpurple shows, typing notices and the buddy list as tab-separated lines and takes commands on stdin: `join`, `info`, `blist`, `send` (IM), `chat`, `typing`, `topic`, `seen`/`unseen` (imitate Pidgin's unseen counter), `action <label>` (account menu), `answer <n>` (press a dialog button; dialogs and notices print as `REQUEST`/`NOTIFY` lines), `menu chat|buddy <id>` (first buddy-list context menu entry), `open <user>` (an IM window), `quit`; `blist` ends with a `BLISTEND` line). It registers the plugin search path before the core starts so that saved accounts restore properly; runs within one profile directory share `accounts.xml` and the sync token, which is how restarts are tested.
- **JS peer** (`dev/setup-jspeer.sh` → `dev/jspeer/node_modules`, matrix-js-sdk with Rust crypto): `tests/integration/conftest.py::JsPeer` drives `dev/jspeer/peer.mjs` over JSON lines; E2EE and verification tests skip without it. Node ≥ 20: matrix-js-sdk 45 calls `Promise.withResolvers` (Node 22+) in its rust-crypto sync loop, which `peer.mjs` polyfills, and it asks to verify a device only after downloading the device list (otherwise "Not a known device" on slow machines). Chosen because it is an independent implementation of the same protocol.
- **Local Synapse** (`dev/setup-synapse.sh` → `.venv-synapse`, pinned by pip to the latest release; 1.166.0 when M1 was written): started per test session by `tests/integration/conftest.py` with a generated config on a free port, users registered through the shared-secret admin API, devices counted through the admin API.
- **Run:** `dev/setup-venv.sh && dev/setup-synapse.sh` once, then `.venv/bin/python -m pytest tests`. The plugin tests run `dev/install.sh` themselves (Meson build + install into `/tmp/pymatrix-profile` + vendored dependencies, ~20 s the first time); the Synapse tests skip when `.venv-synapse` is missing.
- **Integration/manual:** Pidgin 2 (isolated profile, `xvfb-run` for unattended smoke runs) + Element X on a local Synapse; checklist per milestone acceptance.
- Shim has no logic beyond marshalling; its correctness is exercised by the harness plus the manual checklist.

## 10. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| libpurple 2 has no GIR; the shim is extra C to maintain | More code and a second language | Keep the shim minimal and logic-free (M0: ~1040 lines of C/headers for protocol table, 3 classes, enums, util; host plugin 183) |
| Wrapper objects outliving libpurple structs (`PurpleAccount`, `PurpleConversation`) | Use-after-free crash | Wrappers hold names, re-resolve on every call and raise `GLib.Error` when stale (done for account/connection in M0); same rule for conversations/chats; never cache raw pointers across callbacks |
| Embedded CPython inside Pidgin (GIL, thread teardown, no unload) | Crashes on disable/exit | `g_module_make_resident`, GIL discipline in trampolines, stop all threads in `close`, M0 stress test |
| Python 3.13 / venv / `python3-gi` ABI mismatch | Import failures at load | Single interpreter version pinned; venv with `--system-site-packages`; verified in M0 |
| Build prerequisites (`gobject-introspection`, meson) need root | Cannot build on a locked-down box | Documented; `pip` for meson/ninja; `cffi` fallback avoids `g-ir-scanner` |
| libpurple 2 cannot edit/delete shown messages, no chat-typing, no receipts UI | UX gap vs Element X | §5 text conventions; accepted, documented |
| nio lacks cross-signing/key backup | Device unverified; old history unreadable unless another session forwards keys | Documented in the README; backend boundary allows matrix-rust-sdk later |
| Homeservers moving to OIDC-only | Password login rejected | SSO sign-in with the browser (M6); tested against Synapse with a mock CAS only, so a real MAS/OIDC server may refuse the loopback redirect URL |
| Blocking calls on the main thread | UI freezes | All network/crypto in the asyncio thread; main thread only marshals |
| Access token in `accounts.xml` | Same exposure as stored passwords | Document; keyring plugins; optional "don't save, re-login" |
| PyGObject installs GLib log handlers when `gi` is imported | GLib warnings/criticals of the whole Pidgin process (also other plugins and Pidgin itself) are re-emitted as Python `warnings` lines (`<sys>:0: Warning: …`). Investigated in M1: they still reach stderr, only the format/destination changes | Accepted; revisit only if it gets in the way |
| Icons are looked up in the system's pixmaps directory | A profile-only install (`dev/install.sh`) still logs a pixbuf error | Fixed for installs under a prefix (M6); accepted for private profiles |
| The .deb is tied to the build machine's Python minor version and architecture, and bundles binary wheels (vodozemac) | It must be rebuilt per distribution release | Documented; `build-deb.sh` is one command |
| A sync that hangs on a half-dead connection is only noticed after 45 s (request timeout) unless a suspend is detected | Slow recovery after a Wi-Fi change without suspend | Accepted |
| Changing the username or homeserver option abandons the saved session | The old device stays registered on the server | Accepted; document. Removing devices needs a logout call libpurple 2 does not offer on account deletion |
| TLS failure path (`ENCRYPTION`) and `.well-known` over real TLS are only covered by code reading / loopback tests | Possible surprises with real homeservers | Try against a real homeserver before M3 ends |
| nio's SAS was wrong for every other client (commitment, emoji, MAC) | Verification with Element would have failed | Corrected in `sas.py`; the js-sdk interop tests guard it; re-check when nio is updated (pin the version) |
| Keys are only as safe as the Pidgin profile (store passphrase in `accounts.xml`) | Same exposure as the access token | Documented in the README |
| No cross-signing: verification is local trust between our own sessions | Other users' sessions stay unverified; Element shows our session as unverified | Documented; messages are still end-to-end encrypted |
| Interop was tested with matrix-js-sdk and a nio peer that encrypts like the Dart SDK, not with Element X or FluffyChat themselves | Element X specific behaviour (e.g. its verification flow or key sharing policy) may differ | Try it by hand once Element X is at hand |
| Pidgin's numbering of dialog buttons differs from libpurple's documentation | A plugin that trusts the number acts on the opposite button (verification and leave dialogs did) | One callback per button in the shim; the harness passes Pidgin's reversed numbers; real Pidgin checked |
| History is shown after the window opened, and loads through `/messages` on every window | Lines arrive a moment late; a second window repeats the request; rooms with huge member lists show user IDs for unknown senders | Live lines are held back until the history is in (so the order is right); accepted |
| Redactions are reported for messages seen in this session (with a quote) and also for unseen ones (without), so removing a reaction that predates the session can show as "deleted a message" | Occasional misleading line | Accepted; the quote cache is not persisted |
| A second direct room with the same person is a chat, and which room is the IM can change between sessions (the most recently active wins) | Incoming IMs of the other room appear in a chat window instead | Accepted |
| Read receipts depend on Pidgin's undocumented `unseen-count` conversation data (read in the shim) | A Pidgin change, or a UI that never sets it (Finch?), would make receipts wrong (never or always sent) | Verified with Pidgin 2.14.14 only; keep the signal and the data key in one place (`pgi-protocol.c`) |
| Messages are acknowledged as sent before the server accepted them | A crash or a lost connection right after typing loses the message; the error line only appears if the request itself fails | Accepted (libpurple's synchronous send API); revisit if it bites |
| nio does not fill `room.read_receipts` for receipts that carry a thread id (`"main"`) | Nothing of ours reads it; the tests look at the receipt events themselves | Noted |

## 11. Decisions taken (change on request)
1. Target libpurple **2.14** / Pidgin 2 + Finch (reverted from Pidgin 3; no release date).
2. PyGObject via a minimal annotated C shim (`Pgi`) + a C host plugin that embeds CPython. **Confirmed in M0**; the `cffi` fallback is not needed.
3. matrix-nio (vodozemac) as engine behind a gi-free boundary; matrix-rust-sdk as escalation path.
4. Password login first; SSO/OIDC in M6.
5. Edits/redactions/reactions rendered as extra lines (libpurple 2 limitation).
6. `reference/` is git-ignored, not vendored.
7. Protocol id is `prpl-pymatrix` (not `prpl-matrix`): avoids a clash with Debian's `purple-matrix` package. It is stored in `accounts.xml`, so it must not change later.
8. Saved session lives in hidden account settings (`matrix_*` in `accounts.xml`, same exposure as a stored password); disconnecting never logs out; a changed username/homeserver option abandons the saved session (and orphans its device on the server).
9. Plain HTTP to a homeserver is refused unless the host is loopback (the password would cross the network in clear).
10. Python dependencies are vendored per installation: `pip install --target <plugin_dir>/pymatrix/site-packages` (done by `dev/install.sh`); only PyGObject comes from the distribution (`python3-gi`).
11. **Fresh start shows rooms, not history:** a connect without a saved sync token (first login, or token of another device, or rejected token) lists the rooms but does not replay their last messages; a window shows the recent history when it opens (M5, decision 28). Resuming with a token delivers everything missed (up to 50 events per room; a gap is announced by a system line) flagged as delayed.
12. **Delivery is acknowledged before the sync token is saved** (the main thread confirms it showed a batch): a crash can repeat messages but never lose them. The token lives in `<purple user dir>/matrix/<account>/state.json`, valid only for the same user and device.
13. **Closing a chat window does not leave the room** (libpurple's `chat_leave` just detaches the window). Leaving a room is an explicit action: the buddy-list menu (M5, decision 27).
14. **Media was shown as `[image] name (size) mxc://…`**, not as an https link: homeservers serve media only to authenticated requests nowadays, so a link would not open in a browser. Superseded by decision 43 (attachments are downloaded with the account's credentials); the old form remains the fallback when a download fails.
15. **Direct rooms are IMs and their person is added to the buddy list** (group "Matrix", always offline: there is no presence). libpurple only applies server-side names to buddies, and the buddy alias is what the IM window shows.
16. **Echo and failures:** libpurple echoes IMs the user typed (when `send_im` returns > 0) but not chat messages, so the plugin echoes chat messages itself. Delivery is asynchronous: a failure becomes an error line in the conversation (`Not delivered “…”: reason`); the optimistic echo stays. Messages of one room are sent in order (a lock per room) and with one transaction id per message, so retries after a short rate limit cannot duplicate.
17. **No own-message echo from the server:** an event of our own user that carries `unsigned.transaction_id` was sent by this device (the homeserver tells nobody else) and is not shown again. This also holds across reconnects. Events of our user without it are "sent from another device".
18. **Nothing is ever sent in clear text to an encrypted room.** Encrypted rooms are encrypted (M4); only an account without a key store refuses them with an error line.
19. **Read receipts follow Pidgin's own idea of "seen":** Pidgin keeps the number of unseen messages in the conversation's `unseen-count` data and fires `conversation-updated` (UNSEEN) when it changes. A receipt for the newest message of somebody else is sent when that count is 0 after such an update (window focused or tab selected). Other UIs that do not track it are not supported for receipts.
20. **Sending to a Matrix ID without a direct room creates one** (M5, decision 29); anything else is refused with an error line.
21. **Key store passphrase lives in the account settings:** a random `matrix_pickle_key` (`secrets.token_urlsafe(32)`), created at first login, next to the access token (same trust domain as the saved password). A keyring would be better; libpurple 2 has none.
22. **Unverified sessions are not excluded:** messages go to all sessions of all members (`ignore_unverified_devices=True`) and the room says it is encrypted. Blocking would make every room unusable without cross-signing. Plan text "annotate" = the per-room notice.
23. **Verification is SAS with our own other sessions, both directions.** Without cross-signing other users cannot be verified; Element X cannot start verifications of other sessions, so the menu action exists. A verification marks the session trusted locally on both sides.
24. **Only our own sessions get keys on request** (nio's behaviour; verified sessions only). Stricter than Element, which also forwards to verified sessions of other users; safe.
25. **Interop is proven with matrix-js-sdk**, and the SAS of nio is replaced where wrong (`sas.py`). Pin nio when updating; the interop tests will fail loudly if nio or the SDK changes behaviour.
26. **Invitations use libpurple's chat-invite dialog**, also for direct ones. Synapse leaves `is_direct` out of the stripped invite state (and nio keeps only the member, name and alias events), so an invitation to a room without name and alias is treated as a person. Accepting a direct invitation files the room in `m.direct`.
27. **Leaving is a buddy-list menu entry with a confirmation** ("Leave Room"/"Leave Conversation", `blist_node_menu`); there is no `/leave` hook (libpurple's own `/leave` only closes the window).
28. **History is shown per opened window**, from the server (`/messages`), not from a local store: `history_lines` lines (default 30), delayed, before anything that arrives live in the meantime. Nothing is persisted, so a second window shows it again.
29. **New direct rooms are `trusted_private_chat`, encrypted when the account has keys** (what Element does), the other person is only invited: they see the messages once they accept. Inviting a person that does not exist is not an error for Synapse (the room is created anyway).
30. **Dialog answers are not read from libpurple's argument**, but from which callback ran (Pidgin numbers the buttons in reverse). The harness imitates that numbering.
31. **Sign-in method is chosen by the password field:** a password means password login (never SSO); an empty password means a saved session, else SSO if the homeserver offers it, else an error. No extra account option. The Matrix ID used by SSO may differ from the typed name; the typed name only serves discovery and the key store location.
32. **Real libpurple for behaviour, a fake Pgi for logic:** the harness-driven plugin tests replace the originally planned "glue tests" for the behaviour that only shows against the real libpurple and Pidgin (button numbering, buddy list persistence, dialogs). The glue's own logic (dispatch, error mapping, history ordering, dialog answers) is covered by unit tests with a fake `Pgi`/`GLib` (`tests/unit/conftest.py`), which run in ~1.5 s without libpurple; neither layer replaces the other.
33. **Outages are handled inside the plugin first** (retry with backoff for 3 minutes), libpurple's reconnect second, so that a Wi-Fi blip does not produce an error dialog.
34. **Version 0.6.2** (0.6 = milestone 6; 0.6.1 = the encrypted-verification fix; 0.6.2 = own device name and package name; 0.6.3 = key requests for history, logging to the debug window; 0.6.4 = key requests are logged; 0.6.5 = an IM shows its history again when reopened; 0.6.6 = our own lines in an IM from history stay "sent"; 0.6.7 = deleted encrypted messages are not called unreadable; 0.6.8 = people stay visible when offline buddies are hidden; 0.6.9 = verification requests in a room, and unreadable events are logged with their id; 0.6.10 = their wording for our own lines; 0.7.0 = attachments downloaded, images inline; 0.7.1 = encrypted attachments decrypted); nio is pinned to the exact version the SAS corrections were written for.
35. **Keys are asked for wherever something is unreadable, and again once we are trusted** (0.6.3, found on a real account): history lines that cannot be decrypted are remembered and their keys requested like live ones (before, a fresh start requested nothing, so old chats stayed unreadable); a request left over from an earlier run (nio keeps them in its store) is withdrawn and made again, so is every pending one after a verification succeeds (clients such as the Dart SDK ignore requests of sessions they do not trust yet and nio would never ask twice); a line that becomes readable later is shown as a delayed line, but opens no window by itself. Without key backup (decision above) this is the only way old messages become readable, and only if another session of the account still has the keys and trusts this one.
36. **Python logging goes to Pidgin's debug window** (Help ▸ Debug; `purple_matrix` at info, `nio` at warning, `nio.crypto` at info), so that decryption problems can be diagnosed.
37. **A direct room is named after the person**, not after nio's `display_name`, which says "Empty Room" when the other person left or their member event is not loaded.
38. **History is per window**, for chats and IMs alike (0.6.5). The decrypted keys themselves are kept: forwarded and received megolm sessions are saved in the nio store (`<profile>/matrix/<account>/keys`), so they are never requested twice once they arrived; only sessions still unreadable are asked for again, once per run.
39. **Our own lines in an IM are written with `purple_conv_im_write`, not `serv_got_im`** (0.6.6): libpurple's `serv_got_im` marks every message as received (`flags |= PURPLE_MESSAGE_RECV`), so Pidgin showed our own history lines (and messages from our other sessions) in somebody else's colour. Chats go through `serv_got_chat_in`, which decides by the chat nick and was right already.
40. **A redacted event is never shown as "unable to decrypt"** (0.6.7): its content is gone, so a decryption is impossible and a key request pointless (FluffyChat: "Redacted by (the author)", Element: "Message removed"). The redaction event, now also fetched with the history, says who deleted what.
41. **People are always shown, with no presence** (0.6.8): Matrix does define presence, but it is optional, off by default and not delivered in `/sync` (Element does not show it either), so this client reports none. Pidgin and Finch both honour the per-buddy `show_offline` flag, which the shim sets when it puts a person in the buddy list, so hiding offline buddies does not hide them; they still read "Offline", which is the honest state to show.
42. **An unreadable event is logged with its event id, sender, device and session** (0.6.9), so that it can be matched with what other clients show for the same event (they differ only when they can decrypt it: an event of type `m.room.encrypted` says nothing about its content until decrypted). A verification request sent into the room (some clients do that) is shown as a request instead of its fallback text.
43. **Attachments are downloaded into `<profile>/matrix/<account>/media`** (0.7.0): once per file, named `<hash of the mxc>-<file name>` (the name is sanitised and never contains a path), up to 100 MB, with the account's credentials on the asyncio thread, before the line is written (so the picture appears with the message, not after a redraw later). Images are shown inline through libpurple's image store (`<IMG ID>`) plus a `file://` link; other files only get the link. A file that cannot be downloaded leaves the old `mxc://` text. The files are **not encrypted** on disk: like any downloaded attachment they are readable by whoever reads the profile directory.
44. **Encrypted attachments are decrypted before they are saved** (0.7.1): Element X and most mobile clients upload pictures with `content.file` (AES-CTR, key and SHA-256 in the event) instead of `content.url`; the file on the homeserver is ciphertext. Saved under `<hash>-e-<name>`, so that files a 0.7.0 client saved (ciphertext) are never mistaken for decrypted ones and are downloaded again.
