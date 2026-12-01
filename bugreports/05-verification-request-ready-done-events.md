# No event classes or helpers for `m.key.verification.request`, `.ready` and `.done`

* matrix-nio 0.26.0 (`nio/events/to_device.py`, `nio/crypto/olm_machine.py`)

## Expected

The SAS flow starts with `m.key.verification.request` → `.ready` → `.start` (Matrix spec, "Key verification
requests") — and ends with `.done`. A client library that offers verification should represent these events and
carry a verification from a request to a SAS.

## Actual

`ToDeviceEvent.parse_event` knows `.start`, `.accept`, `.key`, `.mac`, `.cancel` only; `.request`, `.ready`, `.done`
fall through to `UnknownToDeviceEvent`. There is no API to answer a request (`ready`), to start a SAS for an
existing request, or to send `done`; `Olm.handle_key_verification` only reacts to `start`, so the request phase is
left entirely to the application.

Consequence: an application must parse raw dictionaries of unknown events, build `Sas` objects by hand and
register them in `olm.key_verifications` — exactly what this client does.

## Reproduction

`nio.events.ToDeviceEvent.parse_event({"type": "m.key.verification.ready", ...})` returns
`UnknownToDeviceEvent`. None of `KeyVerificationRequest`, `KeyVerificationReady`, `KeyVerificationDone` exist.

## Workaround in purple-pymatrix

`src/purple_matrix/matrix_backend/verification.py` implements the whole request flow itself:

* unknown payloads are inspected in `_handle_one` (`isinstance(event, nio.UnknownToDeviceEvent)`),
* requests in `_on_request`, `ready` in `_on_ready` (which constructs `SpecSas` and puts it into
  `client.olm.key_verifications`, ~line 233),
* `done`/`cancel` are sent through plain `ToDeviceMessage`s (`VerificationManager._send`).

## Suggested fix

Add the three event classes, handle `ready`/`request` in the machine (or provide a `KeyVerificationManager` in
`nio.client`), and helpers to start/accept/complete a request.
