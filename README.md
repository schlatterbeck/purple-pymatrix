# purple-matrix (Python)

A text-only [Matrix](https://matrix.org) client for **Pidgin 2** and **Finch** (libpurple 2.14), written in Python
(matrix-nio) and loaded through a small C host plugin that embeds CPython. Protocol id: `prpl-pymatrix`.

Status: password login, rooms as chats, direct rooms as IMs, formatted text, typing, read receipts, topics,
**end-to-end encryption**, invitations, joining by ID or alias, leaving, starting conversations and recent history
(milestones M0–M5 of `plan.md`). Not yet: creating rooms, SSO/OIDC login.
No audio, video or calls, ever.

## Install (development layout)

```
dev/setup-venv.sh                 # once: .venv with the test dependencies
dev/install.sh [profile-dir]      # Meson build + install + vendored Python dependencies (default /tmp/pymatrix-profile)
pidgin -c /tmp/pymatrix-profile -d
```

Needs `libpurple-dev`, `python3-gi`, `gobject-introspection`, Meson and a C compiler. Add an account of type
"Matrix"; the username is the full Matrix ID (`@you:example.org`), the homeserver is discovered from the domain
(`.well-known`) unless set in the advanced options. Plain HTTP is accepted for loopback only.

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

## Tests

```
dev/setup-venv.sh && dev/setup-synapse.sh && dev/setup-jspeer.sh   # once (the last needs node/npm)
.venv/bin/python -m pytest tests
```

A local Synapse is started by the tests; encryption tests use a matrix-js-sdk peer (`dev/jspeer`) and skip
without it. See `plan.md` §9.
