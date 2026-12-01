# `room_messages()` returns encrypted events undecrypted, unlike `/sync`

* matrix-nio 0.26.0 (`nio/client/base_client.py`, `nio/responses.py`)

## Expected

Events received through `/sync` are decrypted by the library (`base_client.py` ~line 1109 replaces the timeline
event with `decrypt_event(...)`). `/messages` (back-pagination, history) behaves the same way, or documents that
it does not.

## Actual

`room_messages()` returns `MegolmEvent`s as they came from the server; the caller has to call
`client.decrypt_event(event)` for every event and handle `EncryptionError` itself, although `olm` is configured and
the library already does this for sync. There is no flag or helper for "decrypt paginated events".

## Reproduction

```
resp = await client.room_messages(room_id, limit=10)
type(resp.chunk[0])            # MegolmEvent even for events that decrypt fine in /sync
await client.decrypt_event(resp.chunk[0])   # -> RoomMessage
```

## Workaround in purple-pymatrix

`src/purple_matrix/matrix_backend/sync.py`:

* `SyncLoop.history` decrypts every `MegolmEvent` of each page (~line 406) and remembers those that fail for a
  later key request;
* `SyncLoop._decrypt_late` does the same for events whose key arrived later (~line 312).

## Suggested fix

Decrypt in `room_messages()` like in the sync handler (or expose `decrypt=True`), and document the behaviour.
