# Olm-encrypted verification messages are dropped as "unsupported"

* matrix-nio 0.26.0 (`nio/crypto/olm_machine.py`)
* Found with FluffyChat (matrix-dart-sdk), which encrypts **every** verification message

## Expected

`m.key.verification.*` to-device messages may be sent encrypted (Matrix spec, "Verification": "if the
verification messages are encrypted, clients must ensure that all the recipient's unverified devices receive the
keys necessary to decrypt the messages"). A receiving client has to decrypt them and handle them exactly like
plain ones.

## Actual

`Olm._handle_olm_event` (~line 1238) only knows `m.room_key`, `m.forwarded_room_key` and `m.dummy`; everything
else is logged and discarded:

```python
logger.warning(f"Received unsupported Olm event of type {payload['type']}")
return None
```

`Olm.handle_to_device_event` (~line 397) only feeds *plain* `KeyVerificationEvent`s to
`handle_key_verification`, so even if a decrypted verification payload were returned it would not be processed.

Observed with FluffyChat: the phone accepts the request and sends an encrypted `m.key.verification.ready`;
Pidgin never sees it, never sends `start`, and the phone waits forever ("Waiting for partner to accept the
request"). The same happens for a request *started* from the phone.

## Reproduction

1. A nio client A (`CryptoEvent` callbacks, `request_own_user_verification`).
2. A second client B that sends its verification to-device messages as `m.room.encrypted` Olm messages
   (`sendToDeviceEncrypted` in the Dart SDK; the test emulates it with `Olm._olm_encrypt`).
3. A sees nothing after its own request.

Tests: `tests/integration/test_e2ee_synapse.py::test_a_verification_we_start_works_with_a_client_that_encrypts_its_answers`
and `...started_by_a_client_that_encrypts_its_messages_is_seen`.

## Workaround in purple-pymatrix

`src/purple_matrix/matrix_backend/sas.py`, `install()`:

* `_handle_olm_event` turns a decrypted `m.key.verification.*` payload into the matching `ToDeviceEvent`
  (`ToDeviceEvent.parse_event`), so the client's sync sees it like a plain one;
* `_handle_to_device_event` hands the decrypted `KeyVerificationEvent` to `Olm.handle_key_verification`.

## Suggested fix

Parse and dispatch decrypted verification payloads in `_handle_olm_event`; a test with a peer that encrypts its
messages would have caught this.
