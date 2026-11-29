# Matrix protocol plugin for libpurple 2 (Python / PyGObject)

Text-only Matrix client, delivered as a protocol plugin for **libpurple 2.14** (the version installed on this machine) so it works in Pidgin 2 and Finch. Status: **M0 (feasibility spike) done**, see §8.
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
- Media upload. Incoming media (`m.image/file/audio/video`) is one text line: `[image] name.png (4.2 MB) https://<hs>/_matrix/client/v1/media/download/...`.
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
  - Wrappers `PgiAccount` (username, password, string/bool settings, `get_connection`) and `PgiConnection` (`set_state`, `report_error`, `got_im`, `got_joined_chat`, `got_chat_in`, `got_chat_left`) in M0. Planned: conversations/chats, `serv_got_chat_invite`, `serv_got_typing`, chat user list and topic, blist chat add/remove, `purple_request_action` (invites, verification), `purple_notify_*`.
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
`matrix-nio[e2e]` (→ `vodozemac`, `aiohttp`, …) in a venv created with `--system-site-packages` (so Debian's `python3-gi` is visible; the venv's Python version must equal the embedded 3.13). Verified in M0 that they import and run in the embedded interpreter when their `site-packages` is on `sys.path` (`PYTHONPATH` for now). Production layout (vendored `--target` dir vs. venv path): M1.

## 4. libpurple 2 ↔ Matrix mapping

| libpurple 2 | Matrix / our behaviour |
|---|---|
| Account: username, password, options | `@user:server` or localpart (+ homeserver option, `.well-known` discovery); password may be blank (`OPT_PROTO_PASSWORD_OPTIONAL`) when an access token is stored |
| `login` / `close`; `purple_connection_set_state` / `…_error_reason` | Password login or token restore → start sync → CONNECTED after first sync; errors mapped to libpurple error reasons (bad credentials, network, unsupported server) |
| Joined room | `PurpleChat` in blist (group "Matrix") + conversation `PurpleConvChat` opened on first incoming message or user action; id = room ID, title = room name/alias |
| 1:1 room (`m.direct`, or 2 members) | IM with the other user's MXID as buddy name; several DM rooms with one person: newest is the IM, the rest fall back to chats |
| `chat_info` / `chat_info_defaults` / `join_chat(components)` / `get_chat_name` | Component `room` = alias or room ID; joins via `/join` |
| `serv_got_chat_invite` + `reject_chat` | Room invites; Pidgin's invite dialog accepts/declines |
| `chat_send` / `send_im` / `send_typing` | `m.room.message` (txn ID de-duplicates the echo); `/me` → `m.emote`; typing only for IMs (libpurple 2 has no chat-typing) |
| Chat user list (`purple_conv_chat_add_users`) | Lazy-loaded members; power level ≥ 50 → op flag |
| `OPT_PROTO_CHAT_TOPIC` / `set_chat_topic` | `m.room.topic` |
| Message with `PURPLE_MESSAGE_DELAYED` + timestamp | Back-pagination / catch-up messages |
| `PURPLE_MESSAGE_SYSTEM` | Join/leave/rename/topic/encryption notices, edit/redaction/reaction lines |
| `purple_markup_html_to_xhtml`, `purple_markup_strip_html` | Outbound: libpurple HTML → `body` (stripped) + `formatted_body` (XHTML subset). Inbound: sanitising HTML → libpurple subset (`b i u s a br font blockquote code pre`, …) |
| Access token | Account setting (stored in `accounts.xml` like libpurple stores passwords; keyring plugins can protect it). nio store in `purple_user_dir()/matrix/<account>/` |
| Read receipts | `m.read` sent when the conversation becomes seen (`conversation-updated`, `PURPLE_CONV_UPDATE_UNSEEN`) — to verify in M0/M3 |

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
plan.md  README.md  pyproject.toml  meson.build  meson_options.txt  .gitignore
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
  plugin.py  protocol.py  bridge.py  log.py          # protocol.py is the M0 echo spike until M1
  [planned] connection.py conversation.py
  [planned] matrix_backend/      # NO gi imports; wraps nio: session.py events.py e2ee.py
  [planned] render/              # inbound.py (event -> libpurple text), outbound.py (libpurple HTML -> body + formatted_body)
tests/                           # [planned] unit/ (no libpurple), glue/ (fake Pgi)
dev/
  m0-harness.c                   # headless libpurple 2 client; built by meson, not installed
  run-m0.sh                      # build + install into /tmp/pymatrix-profile + run harness
  setup-venv.sh                  # .venv (--system-site-packages) + matrix-nio[e2e]
```
Installed layout: `<plugin_dir>/pymatrix.so` (host) and `<plugin_dir>/pymatrix/{libpurple-gi.so, Pgi-1.0.typelib, python/purple_matrix/}`; the host's RUNPATH is `$ORIGIN/pymatrix`, and it sets `GI_TYPELIB_PATH` and prepends `pymatrix/python` (plus `$PYMATRIX_PYTHONPATH` for development) to `sys.path`. Support files live in a subdirectory because libpurple would otherwise probe `libpurple-gi.so` as a plugin.

Dev loop: `meson setup build --prefix=<profile> -Dplugin_dir=plugins && meson install -C build`, then `pidgin -c <profile> -d` (or `dev/run-m0.sh` for the headless harness). Never the system plugin dir.

## 8. Milestones

Each milestone ends with something runnable and an acceptance check.

### M0 — Feasibility spike (go/no-go) — **DONE, result: go**

| Item | Result |
|---|---|
| 1. Prerequisites, Meson build for `host/` + `shim/` | Done. `meson setup build --prefix=<profile> -Dplugin_dir=plugins`; `dev/run-m0.sh` builds, installs and runs the harness |
| 2. Hello plugin | Pidgin 2.14.14 (isolated profile, under Xvfb): plugin probed and loaded, Python side logs `pymatrix: loaded`, a stored account is restored and `login` reaches Python with the `homeserver` option value. The harness checks that the two account options registered from Python are present in the protocol info. **Not verified:** Finch (not installed here), the protocol being selectable in the Add-Account dialog by eye (no GUI interaction) |
| 3. Echo protocol | Headless harness: 20 × (connect → IM echo → chat join → chat echo → disconnect), then plugin unload and `purple_core_quit`, exit 0. The path is Pidgin callback → shim trampoline → Python vfunc → asyncio thread → `Bridge.to_main` → `Pgi.Connection.got_*`. No warnings from our code (the remaining GLib criticals come from the system `libtelegram-tdlib` plugin) |
| 4a. Shim vs `cffi` | Shim works: `class MatrixProtocol(Pgi.Protocol)` with `do_*` vfuncs, registered flags/enums, `GError` → `GLib.Error`. `cffi` not needed |
| 4b. Dependencies in the embedded interpreter | `nio 0.26.0` + `vodozemac 0.10.0` (venv from `dev/setup-venv.sh`) import under the embedded 3.13 and create an Olm account (native Rust extension runs). Currently found through `PYTHONPATH`. Final mechanism for production still open: `pip install --target <support>/python` at install time vs. venv path; decide in M1 |
| 4c. Wrapper lifetime | Wrappers hold names only and re-resolve through `purple_accounts_find()` on every call; a stale wrapper raises `GLib.Error` (`PGI_ERROR_NO_ACCOUNT`/`NOT_CONNECTED`). The Python side drops late callbacks for closed connections. A deliberate "late delivery after close" test is not in the harness yet |
| 4d. Read receipts via `conversation-updated`/UNSEEN | Not tested (needs a UI with conversation windows); moved to M3 |

Also learned in M0: see risk table (PyGObject log handler, icon) and decision 7 (protocol id).

**Acceptance:** echo protocol works end to end in Pidgin 2 and survives connect/disconnect ×20 and clean shutdown — met in the headless harness; Pidgin 2 itself was smoke-tested for load + login dispatch. Finch remains unchecked.

### M1 — Account and login
- Settings: homeserver (with `.well-known`), MXID/localpart, password, device display name.
- Password login via nio; persist `device_id` + access token; restore on next connect; error mapping (bad password, unreachable, rate-limited; cf. Element X `AuthErrorCode`).
**Acceptance:** connect/disconnect/reconnect against a Synapse instance; wrong password gives a clear error.

### M2 — Sync, rooms, incoming text
- `/sync` with a minimal filter (lazy-loaded members); joined rooms → blist chats; room/DM classification via `m.direct`; names, topics, members kept current.
- Incoming `m.text/notice/emote`; HTML → libpurple subset (allow-list sanitiser); media placeholders; state events as system lines; reply/edit/redaction/reaction lines (§5).
**Acceptance:** messages from Element X land in the right Pidgin conversation with author and timestamp; restart neither loses nor duplicates them.

### M3 — Sending
- `send_im` / `chat_send`: body + `formatted_body`, `/me`, txn IDs, post-hoc failure lines; typing for IMs; read receipts; `set_chat_topic`.
**Acceptance:** two-way chat with Element X; no duplicated echo; failures visible.

### M4 — End-to-end encryption
- nio store in `purple_user_dir()`; device/one-time key upload; Megolm decrypt; encrypted send in encrypted rooms; key request/forwarding handling.
- SAS emoji verification via `purple_request_action`; unverified-device policy (default: send, annotate).
- README documents limits (no cross-signing, no key backup).
**Acceptance:** encrypted DM with Element X both ways; SAS verification completes.

### M5 — Room management and history
- Invites (`serv_got_chat_invite`/`reject_chat`), join by alias/ID, leave, start DM from `send_im` to an unknown MXID, create room (if cheap).
- Back-pagination on join into the conversation as `DELAYED` messages with original timestamps.
**Acceptance:** invite → join → chat → leave from Pidgin alone.

### M6 — Polish and release
- SSO/OIDC login (loopback redirect, `m.login.token`): needed for homeservers that dropped password login (Element X targets OIDC/MAS).
- Reconnect with backoff after network loss/suspend; avatars optional; packaging (`make install` to the libpurple plugin dir, optional `.deb`); README; CI for unit + glue tests.

## 9. Testing
- **Unit (no libpurple):** `render/*` (HTML ↔ markup, escaping, reply/edit lines, state-event text), `matrix_backend` with synthetic nio responses. `pytest`.
- **Glue:** `protocol/connection/conversation` run against a pure-Python fake of the `Pgi` API; asserts on the calls libpurple would receive. The Pgi surface is deliberately small to keep the fake cheap.
- **Headless libpurple harness** (`dev/m0-harness.c`, from M0): a real libpurple 2 core without UI on a GLib loop that loads the installed plugin and drives it through the real `PurplePluginProtocolInfo` path (connect, IM, chat, disconnect, unload). Extended per milestone as the scripted counterpart of the manual checklist. Needs a fresh profile (stale `accounts.xml` restores the account before the protocol is loaded and leaves it without presence).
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
| nio lacks cross-signing/key backup | Device unverified; old history unreadable | Documented; backend boundary allows matrix-rust-sdk later |
| Homeservers moving to OIDC-only | Password login rejected | M6 SSO/OIDC; check target homeserver early |
| Blocking calls on the main thread | UI freezes | All network/crypto in the asyncio thread; main thread only marshals |
| Access token in `accounts.xml` | Same exposure as stored passwords | Document; keyring plugins; optional "don't save, re-login" |
| PyGObject installs a GLib log handler when `gi` is imported (seen in M0) | Every GLib warning/critical in the whole Pidgin process (also from other plugins and Pidgin itself) is re-emitted as a Python `warnings` line (`<sys>:0: Warning: …`) instead of reaching Pidgin's debug window | Cosmetic for now; investigate restoring the previous handler after `import gi` (M1) |
| Icon `pixmaps/pidgin/protocols/16/matrix.png` is missing | Pidgin logs a `gdk_pixbuf` error and shows a default icon | Ship icons in M6 |

## 11. Decisions taken (change on request)
1. Target libpurple **2.14** / Pidgin 2 + Finch (reverted from Pidgin 3; no release date).
2. PyGObject via a minimal annotated C shim (`Pgi`) + a C host plugin that embeds CPython. **Confirmed in M0**; the `cffi` fallback is not needed.
3. matrix-nio (vodozemac) as engine behind a gi-free boundary; matrix-rust-sdk as escalation path.
4. Password login first; SSO/OIDC in M6.
5. Edits/redactions/reactions rendered as extra lines (libpurple 2 limitation).
6. `reference/` is git-ignored, not vendored.
7. Protocol id is `prpl-pymatrix` (not `prpl-matrix`): avoids a clash with Debian's `purple-matrix` package. It is stored in `accounts.xml`, so it must not change later.
