# Matrix protocol plugin for libpurple (Python / PyGObject)

Text-only Matrix client, delivered as a protocol plugin for libpurple so it can be used from Pidgin (and Finch).
Reference implementation for behaviour and UX: `reference/element-x-android/` (shallow clone, git-ignored; commit `c8418f4`).

## 1. Goals and non-goals

**Goals**
- Log in to a Matrix homeserver from the Pidgin account dialog; list joined rooms/DMs as conversations.
- Send and receive text: `m.text`, `m.notice`, `m.emote`, with formatted (HTML) bodies mapped to libpurple markup.
- Replies, edits, redactions, reactions (rendered as text), typing notifications, read receipts.
- Invites (accept/decline), join by alias/ID, leave, start a DM, create a room.
- End-to-end encryption (most Element X rooms are encrypted; a client without it is mostly useless).
- Written in Python, talking to libpurple only through PyGObject / GObject Introspection.

**Non-goals (explicit)**
- Voice/video calls, voice messages, widgets, live location, polls, push gateways, spaces UI.
- Media upload. Incoming media (`m.image`, `m.file`, `m.audio`, `m.video`) is shown as a text line:
  `[image] filename.png (4.2 MB) https://<homeserver>/_matrix/client/v1/media/download/...` — no inline rendering, no download manager.
- Element X's UI, onboarding, analytics, rageshake, lock screen, etc.

## 2. Key finding: PyGObject requires libpurple 3

| Fact (verified on this machine / docs) | Consequence |
|---|---|
| Installed: `pidgin`, `libpurple0t64 2.14.14`, `libpurple-dev`. No `purple-3` pkg-config, no `Purple-3.0.typelib`, no `gplugin`. | libpurple 2.x is plain C with no GObject Introspection. It **cannot** be driven by PyGObject. |
| libpurple 3 (`Purple-3.0`, lib version 2.98.x, "Pidgin 3") is fully GObject, ships GIR/typelib; GPlugin ships a Python 3 loader that imports `gi.repository.Purple`. | Target = **Pidgin 3 / libpurple 3 pre-release**. Must be built from source (Mercurial: keep.imfreedom.org/pidgin/pidgin) with GPlugin + Python loader. |
| libpurple 3 API is marked "unstable since 3.0". | Plugin may break between 2.98.x snapshots. Pin the Pidgin 3 revision we develop against. |

Fallbacks if the M0 spike fails (in order): (a) patch around the offending binding gap with a tiny C helper loaded via `ctypes`; (b) a thin C plugin for libpurple 2 embedding CPython. (b) does not satisfy the "pygobject" requirement and is only for discussion if M0 is a hard no-go.

Doc discrepancy to resolve in M0: the GPlugin Python example uses `gi.require_version("GPlugin", "0.0")`, while the namespace is documented as API 1.0. Check the installed typelib.

## 3. Technology choices

### 3.1 Matrix client library
Element X is built on **matrix-rust-sdk** (Kotlin UniFFI bindings, sliding sync, timeline API, send queue, OIDC). Options for Python:

| Option | Pros | Cons |
|---|---|---|
| **matrix-nio 0.26** (asyncio/aiohttp; E2EE via vodozemac since 0.26) | `pip`-installable, sans-IO core, typing/receipts/redactions/reactions/threads/SAS verification, active | No cross-signing, no server-side key backup, no sliding sync (classic `/sync`), no OIDC |
| matrix-rust-sdk via UniFFI Python bindings | Same engine as Element X: sliding sync, cross-signing, backup, timeline, OIDC | No published Python package; needs Rust toolchain + our own binding build; large, unstable FFI surface |

**Decision: matrix-nio**, isolated behind a purple-free module (`matrix_backend`) so the engine can be swapped later without touching the libpurple layer. Known limits we accept for v1: device shows as unverified in Element X; history from before our device joined is undecryptable unless another device shares keys.

### 3.2 Concurrency model
- libpurple/GLib is single-threaded: every libpurple call must happen on the GLib main thread.
- nio is asyncio.
- **Decision:** one dedicated asyncio loop thread per plugin (not per account). Results cross to the main thread via `GLib.idle_add` (one small `Bridge` class). Calls the other way: libpurple vfunc → `asyncio.run_coroutine_threadsafe`; completion via `Gio.Task.return_*` from the main thread.
- Rejected: asyncio-on-GLib policies (extra dependency, unclear with embedded interpreter); blocking HTTP in the main loop.
- Cancellation: the `GCancellable` passed to `*_async` is connected to task cancellation.

### 3.3 Dependencies at runtime
`PyGObject`, `matrix-nio[e2e]`, `aiohttp` (via nio). The plugin must find them from inside the interpreter that GPlugin embeds: ship a `vendor/` site-packages dir (or venv path) added to `sys.path` in `gplugin_plugin_load`. Decide mechanism in M0.

## 4. libpurple 3 ↔ Matrix mapping

| libpurple 3 | Matrix / our code |
|---|---|
| `Purple.PluginInfo` + `gplugin_plugin_query/load/unload` | Plugin entry; registers GTypes, adds protocol to `Purple.ProtocolManager` on load, removes on unload |
| `Purple.Protocol` subclass (`id="matrix"`) | `MatrixProtocol`: `get_default_account_settings` (homeserver URL, device name, SSO toggle later), `validate_account`, `create_connection`, `can_connect_*` |
| `Purple.ProtocolConversation` | `send_message_async`, `leave_conversation_async`, `join_channel_async`, `get_channel_join_details` (room alias/ID), `create_conversation_async` (+ `CreateConversationDetails` for DM/room), `send_typing`, `refresh_async` (back-pagination), `set_title/topic_async` |
| `Purple.ProtocolContacts` | `get_profile_async` (display name, avatar URL), `set_alias_async` (local only) |
| `Purple.ProtocolRoster` | likely unused (Matrix has no roster; DMs come from `m.direct`) |
| `Purple.Connection` subclass | `MatrixConnection`: `connect_async/finish` (login or token restore, start sync), `disconnect_async/finish` (stop sync, close session), `set_display_name_async`, `set_presence` |
| `Purple.Conversation` (`ConversationType` DM / channel / group DM) | One per joined room; type from `m.direct` + member count; id = room ID |
| `Purple.ConversationMember` / `Purple.Contact(Info)` | Room members / users (`@user:server`, display name, avatar) |
| `Purple.Message` (id, author, contents, timestamp, attachments) | Event ID ↔ message id; edits/redactions update the existing message (the reason libpurple 3 exists) |
| `Purple.TypingState` | `m.typing` ephemeral events both ways |
| `Purple.AuthorizationRequest` / `Purple.Notification` | Room invites (accept/decline) and error notices |
| `Purple.CredentialManager` | Access token (never in plain account settings) |
| `Purple.History` | Local log; back-pagination fills gaps on open |
| `Purple.Image` / avatars | Optional, M6 |

To verify in M0: markup format `Purple.Message.contents` expects (plain vs. HTML subset); how a protocol creates/registers conversations and pushes incoming messages into `ConversationManager`; whether PyGObject can implement the `*_async/*_finish` vfunc pairs with `Gio.Task` (expected yes, but unproven for Purple).

## 5. Element X as behavioural reference

Consult, don't port. Kotlin/Compose code is not reusable; the value is in flows, edge cases and text rendering.

| Concern | Look at |
|---|---|
| Login flow, homeserver discovery, error codes | `libraries/matrix/api/.../auth/`, `features/login/impl/` |
| Sync lifecycle and states | `libraries/matrix/api/.../sync/` |
| Room list, DM detection, summaries, latest event | `libraries/matrix/api/.../roomlist/`, `features/home/` |
| Timeline items, edits, replies, redactions, local echo | `libraries/matrix/api/.../timeline/`, `features/messages/` |
| Membership, power levels, invites | `.../room/`, `features/invite/`, `features/joinroom/`, `features/roomdetails/` |
| Start chat / create room | `features/startchat/`, `features/createroom/` |
| Rendering state events as text ("X joined", "topic changed") | `libraries/eventformatter/` |
| HTML subset used in `formatted_body` | `libraries/htmlrenderer/` |
| Encryption setup, verification | `libraries/matrix/api/.../encryption/`, `.../verification/`, `features/verifysession/` |

## 6. Repository layout

```
plan.md
README.md                     # user-facing install/usage (written at M1)
.gitignore                    # reference/, build outputs, vendor/
pyproject.toml
reference/element-x-android/  # reference clone, not part of the project
dev/
  build-pidgin3.sh            # meson build of gplugin(+python loader) and pidgin 3 into a prefix
  env.sh                      # exports GI_TYPELIB_PATH, PURPLE_PLUGIN_PATH, LD_LIBRARY_PATH, PYTHONPATH
src/purple_matrix/
  plugin.py                   # gplugin_plugin_query / load / unload (entry point)
  protocol.py                 # MatrixProtocol
  connection.py               # MatrixConnection
  conversation.py             # room <-> Purple.Conversation glue, message push/update
  bridge.py                   # asyncio thread <-> GLib main loop
  matrix_backend/             # NO gi/purple imports; wraps nio
    session.py                # login, token restore, store, sync loop
    events.py                 # our dataclasses: RoomSummary, Message, Member, Invite, ...
    e2ee.py                   # keys, verification
  render/
    inbound.py                # Matrix event -> text/markup (incl. state events, media placeholders)
    outbound.py               # purple markup -> body + formatted_body
tests/
  unit/                       # matrix_backend + render, no libpurple needed
  integration/                # against a local Synapse container; and headless Purple 3 core
```
Entry-point packaging (how GPlugin discovers a Python plugin: file/dir layout in `PURPLE_PLUGIN_PATH`) decided in M0.

## 7. Milestones

Each milestone ends with something runnable and a stated acceptance check.

### M0 — Environment and feasibility spike (go/no-go)
1. `dev/build-pidgin3.sh`: build GPlugin (with GI + Python loader), Birb, HASL, Seagull, Traversity as required, then Purple/Pidgin 3 into a local prefix via meson (`meson devenv` is the project's recommended workflow; do **not** install over system Pidgin 2). Pin revisions.
2. Hello-world Python plugin (GPlugin doc skeleton) shows up and loads in Pidgin 3 and Finch 3.
3. Minimal `Purple.Protocol` subclass in Python appears in the account dialog; a `Purple.Connection` subclass reaches "connected" via `connect_async/finish`.
4. Fake backend: sending a message in a conversation produces an incoming echo via the asyncio thread → `Bridge` → libpurple.
5. Settle: dependency visibility from the embedded interpreter, markup format, GPlugin typelib version, thread-safety/GIL behaviour with GPlugin's Python loader.
**Acceptance:** echo "protocol" works end to end in Pidgin 3. If any of 3–4 is impossible, write up the gap and take a fallback from §2.

### M1 — Account and login
- Account settings: homeserver (with `.well-known` discovery), user ID/localpart, password, device display name.
- Password login via nio; persist `device_id` + access token (CredentialManager); restore session on next connect.
- Connection state mapping and human-readable errors (bad password, unreachable server, rate limit — compare with Element X's `AuthErrorCode`).
**Acceptance:** connect/disconnect/reconnect against a local Synapse; wrong password reports an error in the UI.

### M2 — Sync, rooms, incoming text
- Run `/sync` loop with a filter limited to what we use (lazy-loaded members, text-relevant events).
- Joined rooms → `Purple.Conversation`s; DM vs channel via `m.direct` and membership; names/topics/members kept in sync.
- Incoming `m.text/m.notice/m.emote`, HTML → libpurple markup (sanitised: allow-list of tags as in `htmlrenderer`), reply fallback stripping, media placeholders, state events as system lines.
**Acceptance:** messages sent from Element X show up in the right Pidgin conversation with correct author and timestamp; restart does not duplicate them.

### M3 — Sending and message lifecycle
- `send_message_async`: plain + formatted body, `/me` as `m.emote`, transaction ID for local echo de-duplication, failure reported through the `Gio.Task` error.
- Edits (`m.replace`) and redactions update/mark the existing `Purple.Message` by event ID; reactions rendered as a text suffix; replies show quoted original.
- Typing notifications (both directions), read receipts (send when the conversation is focused/viewed).
**Acceptance:** edit and delete in Element X reflect in Pidgin and vice versa; no duplicate local echo.

### M4 — End-to-end encryption
- nio store in `Purple.data_dir()/matrix/<account>/`; upload device and one-time keys; decrypt Megolm events; send encrypted messages in encrypted rooms; handle key requests/forwarding.
- Undecryptable events shown as `[unable to decrypt]` with a later retry when keys arrive.
- SAS emoji verification surfaced through libpurple's request API; policy for unverified devices (default: send anyway, mark in UI).
- Document the limits (no cross-signing, no key backup) in README.
**Acceptance:** encrypted DM with Element X in both directions; verified via SAS.

### M5 — Room management and history
- Invites as `AuthorizationRequest`/notification: accept/decline; join by `#alias:server` or `!id`; leave; start DM; create room.
- Back-pagination on open/`refresh_async` into `Purple.History`; room directory search only if cheap.
**Acceptance:** full invite → join → chat → leave loop from Pidgin alone.

### M6 — Polish and release
- SSO / OIDC login (loopback redirect listener; nio supports `m.login.token`); Element X uses OIDC/MAS where the server requires it, so this is needed for many modern homeservers.
- Avatars, display-name changes, reconnect with backoff after network loss/suspend.
- Packaging (meson or plain install script into the Purple plugin dir), README, CI that runs unit tests and the Synapse integration test.

## 8. Testing strategy
- **Unit (no libpurple):** `render/*` (HTML ↔ markup, escaping, reply fallback, state-event text) and `matrix_backend` with recorded/synthetic nio responses. Runs anywhere with `pytest`.
- **Integration:** Synapse in a container with scripted users (one driven by nio as the "peer"); asserts on what the plugin pushes into a headless Purple 3 core (no GUI).
- **Manual:** Pidgin 3 + Element X on the same account for UX comparison, per milestone acceptance checklist.
- libpurple-facing glue is kept thin so most logic is covered by unit tests.

## 9. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Pidgin 3 is pre-release; API unstable; must be built from source | Users cannot just `apt install`; breakage between snapshots | Pin revision; document build; M0 gate; track upstream |
| PyGObject vfunc implementation for abstract `Purple.Protocol` / interfaces with `GTask` callbacks unproven | Could block the whole approach | M0 spike before any Matrix code |
| Embedded interpreter in GPlugin cannot see our dependencies | Plugin fails to load | Vendored `sys.path` strategy decided in M0 |
| nio lacks cross-signing/key backup | Device unverified; old encrypted history unreadable | Documented; abstraction allows moving to matrix-rust-sdk later |
| Threading mistakes (libpurple called off main thread) | Crashes, corruption | Single `Bridge`; assert on main thread in debug builds |
| Homeservers moving to OIDC-only login | Password login rejected | M6 SSO/OIDC; check target homeserver early |
| Wrong markup assumptions in `Purple.Message` | XSS-like injection / garbled text | Settle in M0; allow-list sanitiser; unit tests |

## 10. Decisions taken (change on request)
1. Target libpurple 3 / Pidgin 3 (only option compatible with PyGObject).
2. matrix-nio as engine behind an internal boundary; matrix-rust-sdk as escalation path.
3. Password login first; SSO/OIDC in M6.
4. `reference/` is git-ignored, not vendored.
