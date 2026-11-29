# Matrix protocol plugin for libpurple 2 (Python / PyGObject)

Text-only Matrix client, delivered as a protocol plugin for **libpurple 2.14** (the version installed on this machine) so it works in Pidgin 2 and Finch.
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

## 3. Architecture

```
Pidgin/Finch (GLib main thread)
 └─ matrix.so  (C, "host plugin")  ── embeds CPython 3.13, exports purple_init_plugin,
    │                                 fills PurplePluginInfo/PurplePluginProtocolInfo,
    │                                 each callback → GObject vfunc on a PgiProtocol instance
    └─ libpurple-gi.so + Pgi-1.0.typelib   ("shim": GObject façade over libpurple 2, introspectable)
        └─ Python package purple_matrix   (imports gi.repository.Pgi, GLib, Gio)
            ├─ protocol / connection / conversation glue   (main thread only)
            ├─ Bridge: GLib main thread ⇄ asyncio thread
            └─ matrix_backend (no gi imports) ── matrix-nio (+ vodozemac) ── homeserver
```

### 3.1 How PyGObject reaches libpurple 2
PyGObject needs a GIR; libpurple 2 has none, and cannot be annotated reasonably (unannotated `GList*`, `GHashTable*`, `void *user_data`, callback struct tables Python cannot fill). So:
- **Shim library `Pgi`** (C, ~1–2k lines, built with Meson + `g-ir-scanner`): a small, annotated GObject API covering only what we need. It is *our* API, designed for Python, not a 1:1 mirror of libpurple.
  - `PgiProtocol` (abstract GObject): virtual methods `login(account)`, `close(connection)`, `send_im`, `send_typing`, `join_chat(components)`, `chat_send`, `chat_leave`, `chat_info`, `set_chat_topic`, `reject_chat`, `get_chat_name`, … The C host plugin installs trampolines in `PurplePluginProtocolInfo` that dispatch to the Python subclass.
  - Wrappers `PgiAccount`, `PgiConnection`, `PgiConversation`, `PgiChat`: getters/setters for the fields we need (username, password, string/bool settings, connection state, conversation name/id) and the actions: `serv_got_im`, `serv_got_joined_chat`, `serv_got_chat_in` (with timestamp + `PURPLE_MESSAGE_DELAYED`/`SYSTEM`/`NO_LOG` flags), `serv_got_chat_invite`, `serv_got_typing`, `purple_conv_chat_add_users/remove_user/set_topic`, blist chat add/remove, `purple_connection_set_state/error_reason`, `purple_request_action` (invites, verification), `purple_notify_*`, debug logging, user dir path, plugin account-option registration.
  - Signal on `PgiConversation`-focus (`conversation-updated` / `PURPLE_CONV_UPDATE_UNSEEN`) for read receipts.
  - Object lifetime: wrappers hold no strong pointer into libpurple; they are invalidated on `account-disconnecting`/`conversation-deleting`; accessing an invalid wrapper raises. (Main risk of this design; see §9.)
- **Host plugin** (`matrix.so`): `purple_init_plugin`, `PurplePluginInfo` (`PURPLE_PLUGIN_PROTOCOL`, id `prpl-matrix`), `PurplePluginProtocolInfo` incl. account options (homeserver URL, device name, "skip history on reconnect"), `g_module_make_resident` (CPython cannot be safely unloaded), `PyConfig` init (isolated, no `sys.argv` parsing, extra `sys.path`), release the GIL after init and `PyGILState_Ensure/Release` in every trampoline.
- PyGObject is also used directly for everything GLib/Gio: main-loop callbacks, timers, `Gio.Cancellable`, file/dir helpers.
- Alternative kept in reserve: `cffi` (API mode, compiled against the real headers) directly on the already-loaded `libpurple.so`. Less C and no `g-ir-scanner` dependency, but not PyGObject. Switch only if the shim proves unmaintainable (M0 decides with evidence).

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
`matrix-nio[e2e]` (→ `vodozemac`, `aiohttp`, …) in a venv created with `--system-site-packages` (so Debian's `python3-gi` is visible; the venv's Python version must equal the embedded 3.13). The host plugin prepends the venv/vendor `site-packages` to `sys.path`. Exact layout decided in M0.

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
plan.md  README.md  pyproject.toml  meson.build  .gitignore
reference/                       # git-ignored reference clones
host/
  matrix_plugin.c                # purple_init_plugin, protocol-info table, embedded CPython, trampolines
shim/
  pgi-*.c / pgi-*.h              # Pgi GObject façade over libpurple 2 (annotated for g-ir-scanner)
  meson.build                    # builds libpurple-gi.so + Pgi-1.0.gir/.typelib
src/purple_matrix/
  plugin.py                      # entry called by the host after interpreter init
  protocol.py  connection.py  conversation.py
  bridge.py                      # main thread ⇄ asyncio thread
  matrix_backend/                # NO gi imports; wraps nio
    session.py  events.py  e2ee.py
  render/
    inbound.py                   # Matrix event → libpurple text (state events, placeholders, reply/edit lines)
    outbound.py                  # libpurple HTML → body + formatted_body
tests/
  unit/                          # matrix_backend + render, no libpurple
  glue/                          # protocol/connection glue against a pure-Python fake of the Pgi API
dev/
  setup-venv.sh                  # venv + pip install matrix-nio[e2e]
  run-pidgin.sh                  # builds, installs into an isolated config dir, runs `pidgin -c <dir> -d`
```
Dev loop uses an isolated profile (`pidgin -c /tmp/purple-matrix-dev -d`) and `~/.purple/plugins`-style per-user install, never the system plugin dir.

## 8. Milestones

Each milestone ends with something runnable and an acceptance check.

### M0 — Feasibility spike (go/no-go)
1. Confirm prerequisites (§2) are installed; set up `meson` build for `host/` + `shim/`.
2. "Hello" plugin: `matrix.so` loads in Pidgin 2 and Finch, embeds CPython 3.13, imports `gi` and `Pgi`, a "Matrix" protocol shows up in the account dialog with the custom options.
3. Echo protocol in Python: `login` → CONNECTED; `send_im`/`chat_send` echoes back through the asyncio thread → `Bridge` → `serv_got_*`. Unloading/disabling the plugin and closing Pidgin do not crash (GIL, `make_resident`).
4. Decide with evidence: shim vs. `cffi` (§3.1); venv/vendor `sys.path` layout; that `nio` + `vodozemac` import under the embedded 3.13; whether `conversation-updated`/UNSEEN works for read receipts; wrapper-lifetime rules.
**Acceptance:** echo protocol works end to end in Pidgin 2 and survives connect/disconnect ×20 and clean shutdown. If shim is infeasible, fall back to `cffi` and update this plan.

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
- **Integration/manual:** Pidgin 2 (isolated profile) + Element X on a local Synapse; checklist per milestone acceptance.
- Shim has no logic beyond marshalling; its correctness is exercised by M0's echo protocol plus the manual checklist.

## 10. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| libpurple 2 has no GIR; the shim is extra C to maintain | More code and a second language | Keep the shim minimal and logic-free; `cffi` fallback decided in M0 |
| Wrapper objects outliving libpurple structs (`PurpleAccount`, `PurpleConversation`) | Use-after-free crash | Wrappers hold identifiers/validity flags, invalidate on libpurple signals, never cache raw pointers across callbacks |
| Embedded CPython inside Pidgin (GIL, thread teardown, no unload) | Crashes on disable/exit | `g_module_make_resident`, GIL discipline in trampolines, stop all threads in `close`, M0 stress test |
| Python 3.13 / venv / `python3-gi` ABI mismatch | Import failures at load | Single interpreter version pinned; venv with `--system-site-packages`; verified in M0 |
| Build prerequisites (`gobject-introspection`, meson) need root | Cannot build on a locked-down box | Documented; `pip` for meson/ninja; `cffi` fallback avoids `g-ir-scanner` |
| libpurple 2 cannot edit/delete shown messages, no chat-typing, no receipts UI | UX gap vs Element X | §5 text conventions; accepted, documented |
| nio lacks cross-signing/key backup | Device unverified; old history unreadable | Documented; backend boundary allows matrix-rust-sdk later |
| Homeservers moving to OIDC-only | Password login rejected | M6 SSO/OIDC; check target homeserver early |
| Blocking calls on the main thread | UI freezes | All network/crypto in the asyncio thread; main thread only marshals |
| Access token in `accounts.xml` | Same exposure as stored passwords | Document; keyring plugins; optional "don't save, re-login" |

## 11. Decisions taken (change on request)
1. Target libpurple **2.14** / Pidgin 2 + Finch (reverted from Pidgin 3; no release date).
2. PyGObject via a minimal annotated C shim (`Pgi`) + a C host plugin that embeds CPython; `cffi` is the fallback.
3. matrix-nio (vodozemac) as engine behind a gi-free boundary; matrix-rust-sdk as escalation path.
4. Password login first; SSO/OIDC in M6.
5. Edits/redactions/reactions rendered as extra lines (libpurple 2 limitation).
6. `reference/` is git-ignored, not vendored.
