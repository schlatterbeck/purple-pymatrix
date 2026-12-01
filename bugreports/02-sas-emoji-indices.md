# SAS emoji are computed from vodozemac's emoji indices as if they were raw bytes

* matrix-nio 0.26.0 (`nio/crypto/sas.py`), vodozemac 0.10.0
* Found against matrix-js-sdk 45.2.0

## Expected

The short authentication string is seven 6-bit values taken from the HKDF output; each maps to the emoji table of
the spec. Both sides must show the same seven emoji (and the same three decimal numbers).

## Actual

`Sas._generate_emoji` (~line 418) gets the emoji indices from vodozemac and then treats them as an 8-bit byte
string, re-grouping the bits into 6-bit groups:

```python
generated_bytes = self.established_sas.bytes(extra_info).emoji_indices
number = "".join([format(x, "08b") for x in generated_bytes])
return [self.emoji[int(x, 2)] for x in map("".join, list(self._grouper(number[:42], 6)))]
```

`emoji_indices` *are already* the seven 6-bit indices, so the regrouping shuffles them. Two nio clients agree
because both shuffle identically; any other client shows different emoji for the same SAS.

The decimal form (`_generate_decimals`, using vodozemac's `decimals`) is correct, which is why the mismatch is
easy to miss.

## Reproduction

Complete a SAS verification between nio and matrix-js-sdk; both show emoji, but they differ.
Test: `tests/integration/test_e2ee_synapse.py::test_a_verification_we_start_works_with_a_client_that_encrypts_its_answers`
(compares the glyph sequences; passes only with the workaround).

## Workaround in purple-pymatrix

`src/purple_matrix/matrix_backend/sas.py`, `SpecSas._generate_emoji`:

```python
return [self.emoji[index] for index in self.established_sas.bytes(extra_info).emoji_indices]
```

## Suggested fix

Index the emoji table directly with `emoji_indices`; add a test with a known HKDF output.
