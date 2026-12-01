# The SAS commitment is a hex digest instead of unpadded base64

* matrix-nio 0.26.0 (`nio/crypto/sas.py`), vodozemac 0.10.0
* Found against matrix-js-sdk 45.2.0 (Element Web's engine)

## Expected

The commitment of `m.key.verification.start` is the **unpadded base64** encoding of
`SHA-256(ephemeral public key || canonical JSON of the start event's content)` (Matrix spec, "Short
Authentication String (SAS) verification", `m.key.verification.accept` and `m.key.verification.key`).

## Actual

`nio/crypto/sas.py` computes and compares the **hex** digest:

```python
obj.commitment = sha256(obj.pubkey.encode() + string_content.encode()).hexdigest()   # ~line 248
calculated_commitment = sha256(key.encode() + ...).hexdigest()                        # ~line 353
```

Other implementations compute base64, so a verification between nio and any other client fails:

* nio starts: the other client rejects `m.key.verification.key` and cancels with
  `m.mismatched_commitment` ("Mismatched commitment").
* nio answers: nio rejects the other client's commitment.

Two nio clients accept each other because both use the wrong encoding, which is presumably why it went unnoticed.

## Reproduction

1. `AsyncClient` A and B (different users or devices), SAS verification (`sas = Sas(...)`, `start_verification()`).
2. Run the same flow with matrix-js-sdk (`requestDeviceVerification` + `VerifierEvent.ShowSas`).
3. The js side reports `Mismatched commitment`.

Our interoperation test: `tests/integration/test_e2ee_synapse.py::test_we_ask_another_session_to_verify_us`.

## Workaround in purple-pymatrix

`src/purple_matrix/matrix_backend/sas.py`:

* `commitment(public_key, start_content)` — the spec's base64 form.
* `SpecSas.from_key_verification_start` — recomputes it for incoming starts.
* `SpecSas._check_commitment` — compares with it.

## Suggested fix

Use `base64.b64encode(digest).decode().rstrip("=")` in both places (and add an interop test against
matrix-js-sdk or vodozemac's own `EstablishedSas`).
