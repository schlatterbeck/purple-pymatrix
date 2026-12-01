# Only the legacy `hkdf-hmac-sha256` MAC is offered, computed with the "correct" base64

* matrix-nio 0.26.0 (`nio/crypto/sas.py`), vodozemac 0.10.0
* Found against matrix-js-sdk 45.2.0

## Expected

The spec defines two MAC methods:

* `hkdf-hmac-sha256.v2` — the HKDF output encoded with correct base64 (vodozemac's `calculate_mac`);
* `hkdf-hmac-sha256` — the original method, defined by libolm's *incorrect* base64 encoding, which vodozemac
  reproduces as `calculate_mac_invalid_base64`.

A client should advertise both (v2 preferred) and compute with the function that belongs to the method both sides
chose.

## Actual

* `Sas._mac_v1 = ["hkdf-hmac-sha256"]` (~line 83), so `m.key.verification.accept` never offers `.v2` and
  `receive_accept_event` rejects a peer that only offers `.v2` (~line 260).
* `accept_verification` always sets `chosen_mac_method = "hkdf-hmac-sha256"` (~line 486) even if that method was
  not offered.
* `get_mac`/`receive_mac_event` always use `EstablishedSas.calculate_mac` (the *v2* computation), also when the
  chosen method is the legacy one. Element/FluffyChat compute the legacy method with libolm's encoding, so the
  MACs differ and the verification ends with `m.key_mismatch` ("Key mismatch").

## Reproduction

Start a verification between nio and matrix-js-sdk; it stops at the MAC step with "Key mismatch".
Test: `tests/integration/test_e2ee_synapse.py::test_we_ask_another_session_to_verify_us`.

## Workaround in purple-pymatrix

`src/purple_matrix/matrix_backend/sas.py`, `SpecSas`:

* `_mac_v1 = [MAC_V2, MAC_LEGACY]` (v2 first),
* `_calculate_mac` uses `calculate_mac_invalid_base64` for the legacy method,
* `accept_verification` chooses v2 when the peer offers it,
* `receive_accept_event`, `get_mac`, `receive_mac_event` are copies of nio's with these two changes.

## Suggested fix

Offer both methods, pick one the peer offered, and dispatch the MAC function by the chosen method.
