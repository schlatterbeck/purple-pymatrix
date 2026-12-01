# matrix-nio bugs worked around in purple-pymatrix

Found while building a libpurple client on **matrix-nio 0.26.0** with **vodozemac 0.10.0** (the versions pinned
in `requirements.txt`) and testing against matrix-js-sdk (Element Web's engine), a second nio session, and a
session that encrypts its verification messages like the Dart SDK of FluffyChat.

The libpurple client needs end-to-end encryption and session verification to work with *other* clients, not only
with other nio clients. That is where the first five reports come from: they only show up in interoperation.

| # | Report | Severity | Where the workaround is |
|---|---|---|---|
| 1 | [SAS commitment is a hex digest, not unpadded base64](01-sas-commitment-base64.md) | blocking verification | `src/purple_matrix/matrix_backend/sas.py` (`commitment()`, `SpecSas.from_key_verification_start`, `_check_commitment`) |
| 2 | [SAS emoji are derived from vodozemac's indices as raw bytes](02-sas-emoji-indices.md) | blocking verification | `sas.py`, `SpecSas._generate_emoji` |
| 3 | [Only the legacy MAC is offered, and with the wrong base64](03-sas-mac-method-v2.md) | blocking verification | `sas.py`, `_mac_v1`, `_calculate_mac`, `accept_verification`, `receive_accept_event`, `get_mac`, `receive_mac_event` |
| 4 | [Olm-encrypted verification messages are thrown away](04-encrypted-verification-to-device-events.md) | verification impossible with some clients | `sas.py`, `install()` / `_handle_olm_event` / `_handle_to_device_event` |
| 5 | [`m.key.verification.request` / `.ready` / `.done` have no event classes](05-verification-request-ready-done-events.md) | the request-based flow must be hand-written | `src/purple_matrix/matrix_backend/verification.py` |
| 6 | [`room_messages()` returns encrypted events undecrypted](06-room-messages-not-decrypted.md) | history unreadable without a manual call | `src/purple_matrix/matrix_backend/sync.py` (`SyncLoop.history`, `SyncLoop._decrypt_late`) |

`src/purple_matrix/matrix_backend/sas.py` calls itself a workaround: `install()` replaces `olm_machine.Sas` with
`SpecSas` and patches two `Olm` methods; delete it when nio is fixed and the interoperation tests in
`tests/integration/test_e2ee_synapse.py` pass against matrix-js-sdk and an encrypting peer.
