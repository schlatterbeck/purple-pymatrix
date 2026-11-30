"""matrix-nio's SAS, corrected to interoperate with other clients.

matrix-nio 0.26 moved from libolm to vodozemac and, on the way, broke the short authentication string
protocol for everything except other nio clients (found by testing against matrix-js-sdk, the engine of
Element Web, see tests/integration/test_e2ee_synapse.py):

* the commitment is a *hex* digest instead of unpadded base64 -> "mismatched commitment";
* the emoji are derived from vodozemac's output as if it were raw bytes -> different emoji;
* only the legacy MAC ``hkdf-hmac-sha256`` is offered, and it is computed with the *correct* base64
  although the legacy method is defined by the *incorrect* one -> "key mismatch".

``SpecSas`` fixes these and offers the modern ``hkdf-hmac-sha256.v2`` first. ``install()`` makes nio's
olm machine use it. Remove all of this once nio is fixed.

A fourth problem is not about the SAS itself: nio throws away verification messages that arrive *encrypted*
(Olm, in an ``m.room.encrypted`` to-device event) as "unsupported". Some clients send every verification
message that way, the Dart SDK of FluffyChat for one, so with them nothing after our request was ever seen
(the other side "waited for the partner to accept" forever). ``install()`` makes nio hand such messages on
like plain ones.
"""
from __future__ import annotations

import base64
import hashlib

import logging

import nio.crypto.olm_machine as olm_machine
from nio.api import Api
from nio.crypto import Olm, Sas
from nio.crypto.sas import SasState
from nio.event_builders import ToDeviceMessage
from nio.events import KeyVerificationEvent, ToDeviceEvent
from nio.exceptions import LocalProtocolError

log = logging.getLogger(__name__)

MAC_LEGACY = "hkdf-hmac-sha256"  # computed with libolm's broken base64 encoding
MAC_V2 = "hkdf-hmac-sha256.v2"


def commitment(public_key: str, start_content: dict) -> str:
    """Unpadded base64 of SHA-256(ephemeral key + canonical JSON of the start message)."""
    digest = hashlib.sha256(public_key.encode() + Api.to_canonical_json(start_content).encode()).digest()
    return base64.b64encode(digest).decode().rstrip("=")


class SpecSas(Sas):
    _mac_v1 = [MAC_V2, MAC_LEGACY]  # preference order

    @classmethod
    def from_key_verification_start(cls, own_user, own_device, own_fp_key, other_olm_device, event):
        sas = super().from_key_verification_start(own_user, own_device, own_fp_key, other_olm_device, event)
        sas.commitment = commitment(sas.pubkey, event.source["content"])
        return sas

    def _check_commitment(self, key: str) -> bool:
        return self.commitment == commitment(key, self.start_verification().content)

    def _generate_emoji(self, extra_info: str) -> list[tuple[str, str]]:
        # vodozemac already returns the seven 6-bit emoji indices.
        return [self.emoji[index] for index in self.established_sas.bytes(extra_info).emoji_indices]

    def _calculate_mac(self, value: str, info: str) -> str:
        if self.chosen_mac_method == MAC_LEGACY:
            return self.established_sas.calculate_mac_invalid_base64(value, info)
        return self.established_sas.calculate_mac(value, info)

    # -- the following are nio's own, with the MAC function and the offered methods fixed -----------
    def accept_verification(self) -> ToDeviceMessage:
        message = super().accept_verification()
        # nio always picks the legacy MAC; prefer v2 when the other side offers it.
        if MAC_V2 in self.mac_methods:
            self.chosen_mac_method = MAC_V2
            message.content["message_authentication_code"] = MAC_V2
        return message

    def receive_accept_event(self, event) -> None:
        if not self._event_ok(event):
            return
        if self.state != SasState.created:
            self.state = SasState.canceled
            self.cancel_code, self.cancel_reason = Sas._unexpected_message_error
            return
        if (
            event.key_agreement_protocol not in Sas._key_agreeemnt_protocols
            or event.hash != Sas._hash_v1
            or event.message_authentication_code not in self._mac_v1
            or ("emoji" not in event.short_authentication_string and "decimal" not in event.short_authentication_string)
        ):
            self.state = SasState.canceled
            self.cancel_code, self.cancel_reason = Sas._unknown_method_error
            return
        self.commitment = event.commitment
        self.chosen_mac_method = event.message_authentication_code
        self.chosen_key_agreement = event.key_agreement_protocol
        self.short_auth_string = event.short_authentication_string
        self.state = SasState.accepted

    def get_mac(self) -> ToDeviceMessage:
        if not self.sas_accepted:
            raise LocalProtocolError("SAS string wasn't yet accepted")
        if self.state == SasState.canceled:
            raise LocalProtocolError("SAS verification was canceled, can't generate MAC.")
        key_id = f"ed25519:{self.own_device}"
        info = (
            "MATRIX_KEY_VERIFICATION_MAC"
            f"{self.own_user}{self.own_device}"
            f"{self.other_olm_device.user_id}{self.other_olm_device.id}{self.transaction_id}"
        )
        content = {
            "mac": {key_id: self._calculate_mac(self.own_fp_key, info + key_id)},
            "keys": self._calculate_mac(key_id, info + "KEY_IDS"),
            "transaction_id": self.transaction_id,
        }
        return ToDeviceMessage("m.key.verification.mac", self.other_olm_device.user_id, self.other_olm_device.id, content)

    def receive_mac_event(self, event) -> None:
        if self.verified or not self._event_ok(event):
            return
        if self.state != SasState.key_received:
            self.state = SasState.canceled
            self.cancel_code, self.cancel_reason = Sas._unexpected_message_error
            return
        info = (
            f"MATRIX_KEY_VERIFICATION_MAC{self.other_olm_device.user_id}{self.other_olm_device.id}"
            f"{self.own_user}{self.own_device}{self.transaction_id}"
        )
        key_ids = ",".join(sorted(event.mac.keys()))
        if event.keys != self._calculate_mac(key_ids, info + "KEY_IDS"):
            self.state = SasState.canceled
            self.cancel_code, self.cancel_reason = self._key_mismatch_error
            return
        for key_id, key_mac in event.mac.items():
            try:
                key_type, device_id = key_id.split(":", 2)
            except ValueError:
                self.state = SasState.canceled
                self.cancel_code, self.cancel_reason = self._invalid_message_error
                return
            if key_type != "ed25519":
                self.state = SasState.canceled
                self.cancel_code, self.cancel_reason = self._key_mismatch_error
                return
            if device_id != self.other_olm_device.id:
                continue  # for example the master cross-signing key, which we cannot check
            if key_mac != self._calculate_mac(self.other_olm_device.ed25519, info + key_id):
                self.state = SasState.canceled
                self.cancel_code, self.cancel_reason = self._key_mismatch_error
                return
            self.verified_devices.append(device_id)
        if not self.verified_devices:
            self.state = SasState.canceled
            self.cancel_code, self.cancel_reason = self._key_mismatch_error
            return
        self.state = SasState.mac_received


_nio_handle_olm_event = Olm._handle_olm_event
_nio_handle_to_device_event = Olm.handle_to_device_event


def _handle_olm_event(self, sender, sender_key, payload):
    """nio's version drops verification messages: return them as the events plain ones become."""
    kind = payload.get("type")
    if isinstance(kind, str) and kind.startswith("m.key.verification."):
        log.debug("verification message %s arrived encrypted", kind)
        return ToDeviceEvent.parse_event({"sender": sender, "type": kind, "content": payload.get("content") or {}})
    return _nio_handle_olm_event(self, sender, sender_key, payload)


def _handle_to_device_event(self, event):
    """Plain verification events are acted upon by nio at once; decrypted ones were not."""
    decrypted = _nio_handle_to_device_event(self, event)
    if isinstance(decrypted, KeyVerificationEvent):
        self.handle_key_verification(decrypted)
    return decrypted


def install() -> None:
    """Make nio's olm machine create ``SpecSas`` objects for verifications started by the other side and accept
    verification messages that arrive encrypted."""
    olm_machine.Sas = SpecSas
    Olm._handle_olm_event = _handle_olm_event
    Olm.handle_to_device_event = _handle_to_device_event
