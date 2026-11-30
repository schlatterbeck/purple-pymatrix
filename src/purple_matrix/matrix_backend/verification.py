"""Interactive verification of this session by another session of the same account (SAS, emoji).

The to-device messages around the SAS itself follow the spec flow:

    requester: m.key.verification.request  ->  responder: m.key.verification.ready
    requester: m.key.verification.start    ->  responder: .accept, then both: .key, .mac, .done

nio implements the SAS part (start/accept/key/mac) but not request/ready/done, which
current clients insist on, so those are sent here. Verifying other people needs
cross-signing, which nio lacks; requests from other users are ignored.

No libpurple/PyGObject imports.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import nio

from .sas import SpecSas, install as install_spec_sas
from .events import (
    Event,
    VerificationEnded,
    VerificationRequested,
    VerificationSas,
    VerificationStatus,
)

log = logging.getLogger(__name__)

SAS_METHOD = "m.sas.v1"
REQUEST_MAX_AGE_S = 600  # requests older than this (or from the future) are ignored
VERIFICATION_TIMEOUT_S = 300

Deliver = Callable[[list[Event]], Awaitable[None]]


install_spec_sas()


@dataclass
class _Item:
    tx_id: str
    device_id: str | None  # the other session; unknown while our own request is unanswered
    by_us: bool
    created: float = field(default_factory=time.monotonic)
    ready_sent: bool = False  # we answered their request
    started: bool = False  # the SAS is under way
    sas_shown: bool = False
    done_sent: bool = False
    legacy: bool = False  # began with a bare "start", no request


class VerificationManager:
    def __init__(self, client: nio.AsyncClient, deliver: Deliver) -> None:
        self._client = client
        self._deliver = deliver
        self._items: dict[str, _Item] = {}
        self.on_verified: Callable[[], None] | None = None  # called when a verification succeeded

    # -- helpers -----------------------------------------------------------------------
    @property
    def _me(self) -> str:
        return self._client.user_id

    def _label(self, device_id: str | None) -> str:
        if device_id is None:
            return "another session"
        try:
            device = self._client.device_store[self._me][device_id]
        except KeyError:
            return device_id
        return "%s (%s)" % (device.display_name, device_id) if device.display_name else device_id

    async def _ensure_own_devices(self) -> None:
        olm = self._client.olm
        if olm is not None:
            olm.users_for_key_query.add(self._me)
            await self._client.keys_query()

    async def _send(self, msg_type: str, device_id: str, content: dict) -> None:
        message = nio.ToDeviceMessage(msg_type, self._me, device_id, content)
        resp = await self._client.to_device(message)
        if isinstance(resp, nio.ToDeviceError):
            log.warning("sending %s failed: %s", msg_type, resp)

    async def _cancel(self, item: _Item, code: str, reason: str) -> None:
        await self._send(
            "m.key.verification.cancel", item.device_id or "*",
            {"transaction_id": item.tx_id, "code": code, "reason": reason},
        )

    def _sas(self, tx_id: str) -> SpecSas | None:
        return self._client.key_verifications.get(tx_id)

    def _end(self, item: _Item, text: str, success: bool) -> list[Event]:
        self._items.pop(item.tx_id, None)
        if success and self.on_verified is not None:
            self.on_verified()
        return [VerificationEnded(item.tx_id, text, success)]

    # -- started by the user ------------------------------------------------------------
    async def request(self) -> None:
        """Ask the other sessions of this account to verify this one."""
        tx_id = str(uuid.uuid4())
        await self._ensure_own_devices()
        others = [d for d in self._client.device_store.active_user_devices(self._me) if d.id != self._client.device_id]
        if not others:
            await self._deliver([VerificationEnded(tx_id, "There is no other session of this account to verify with.", False)])
            return
        self._items[tx_id] = _Item(tx_id, None, by_us=True)
        await self._send("m.key.verification.request", "*", {
            "from_device": self._client.device_id,
            "methods": [SAS_METHOD],
            "timestamp": int(time.time() * 1000),
            "transaction_id": tx_id,
        })
        await self._deliver([VerificationStatus(
            tx_id, "Verification requested. Accept the request in another session of your account (for example in Element).")])

    async def accept(self, tx_id: str) -> None:
        """The user agreed to an incoming request."""
        item = self._items.get(tx_id)
        if item is None or item.device_id is None:
            return
        if item.legacy:
            await self._client.accept_key_verification(tx_id)
            item.started = True
        else:
            await self._send("m.key.verification.ready", item.device_id, {
                "from_device": self._client.device_id, "methods": [SAS_METHOD], "transaction_id": tx_id})
            item.ready_sent = True
        await self._client.send_to_device_messages()

    async def decline(self, tx_id: str) -> None:
        item = self._items.get(tx_id)
        if item is None:
            return
        await self._cancel(item, "m.user", "The user declined the verification.")
        self._items.pop(tx_id, None)

    async def confirm(self, tx_id: str, match: bool) -> None:
        """The user compared the emoji."""
        item = self._items.get(tx_id)
        if item is None or self._sas(tx_id) is None:
            return
        if not match:
            await self._client.cancel_key_verification(tx_id, reject=True)
            await self._deliver(self._end(item, "The emoji did not match: the verification was cancelled. "
                                                "If you did not start it, somebody may be trying to impersonate a session.", False))
            return
        resp = await self._client.confirm_short_auth_string(tx_id)
        if isinstance(resp, nio.ToDeviceError):
            log.warning("sending our MAC failed: %s", resp)
        events = await self._finish_if_verified(item)
        if events:
            await self._deliver(events)

    async def cancel(self, tx_id: str) -> None:
        """The user closed a dialog without answering."""
        await self.decline(tx_id)

    # -- events from the other session --------------------------------------------------
    async def handle(self, events) -> list[Event]:
        """Process the to-device events of a sync; returns what the user should be told."""
        out: list[Event] = []
        for event in events:
            try:
                out.extend(await self._handle_one(event))
            except Exception:
                log.exception("verification event %r failed", event)
        out.extend(await self._expire())
        await self._client.send_to_device_messages()  # replies nio queued (our key, cancellations)
        return out

    async def _handle_one(self, event) -> list[Event]:
        if isinstance(event, nio.UnknownToDeviceEvent):
            kind = event.source.get("type")
            content = event.source.get("content") or {}
            if kind == "m.key.verification.request":
                return await self._on_request(event.sender, content)
            if kind == "m.key.verification.ready":
                return await self._on_ready(event.sender, content)
            return []
        if isinstance(event, nio.KeyVerificationStart):
            return await self._on_start(event)
        if isinstance(event, nio.KeyVerificationKey):
            return self._on_key(event)
        if isinstance(event, nio.KeyVerificationMac):
            return await self._on_mac(event)
        if isinstance(event, nio.KeyVerificationCancel):
            return self._on_cancel(event)
        return []

    async def _on_request(self, sender: str, content: dict) -> list[Event]:
        tx_id, device_id = content.get("transaction_id"), content.get("from_device")
        if sender != self._me or not isinstance(tx_id, str) or not isinstance(device_id, str):
            log.info("ignoring a verification request from %s", sender)
            return []
        if device_id == self._client.device_id or SAS_METHOD not in (content.get("methods") or []):
            return []
        age = time.time() - int(content.get("timestamp") or 0) / 1000
        if not -60 < age < REQUEST_MAX_AGE_S:
            log.info("ignoring an outdated verification request (%d s old)", age)
            return []
        if tx_id in self._items:
            return []
        await self._ensure_own_devices()
        self._items[tx_id] = _Item(tx_id, device_id, by_us=False)
        return [VerificationRequested(tx_id, self._label(device_id))]

    async def _on_ready(self, sender: str, content: dict) -> list[Event]:
        item = self._items.get(content.get("transaction_id"))
        device_id = content.get("from_device")
        if item is None or not item.by_us or sender != self._me or not isinstance(device_id, str):
            return []
        if item.device_id is not None:  # another session was faster
            await self._send("m.key.verification.cancel", device_id, {
                "transaction_id": item.tx_id, "code": "m.accepted", "reason": "Another session accepted the request."})
            return []
        if SAS_METHOD not in (content.get("methods") or []):
            return self._end(item, "The other session cannot verify with emoji.", False)
        try:
            device = self._client.device_store[self._me][device_id]
        except KeyError:
            await self._ensure_own_devices()
            device = self._client.device_store[self._me][device_id]
        item.device_id, item.started = device_id, True
        sas = SpecSas(self._me, self._client.device_id, self._client.olm.account.identity_keys["ed25519"], device,
                  transaction_id=item.tx_id)
        self._client.olm.key_verifications[item.tx_id] = sas
        await self._client.to_device(sas.start_verification())
        return [VerificationStatus(item.tx_id, "Verifying with %s..." % self._label(device_id))]

    async def _on_start(self, event: nio.KeyVerificationStart) -> list[Event]:
        if event.sender != self._me:
            log.info("ignoring a verification start from %s", event.sender)
            return []
        item = self._items.get(event.transaction_id)
        if item is None:  # a client that starts without a request
            item = _Item(event.transaction_id, event.from_device, by_us=False, legacy=True)
            self._items[item.tx_id] = item
            return [VerificationRequested(item.tx_id, self._label(event.from_device))]
        if not item.ready_sent or item.started:
            return []
        item.started = True
        await self._client.accept_key_verification(item.tx_id)
        return []

    def _on_key(self, event: nio.KeyVerificationKey) -> list[Event]:
        item, sas = self._items.get(event.transaction_id), self._sas(event.transaction_id)
        if item is None or sas is None:
            return []
        if sas.canceled:
            return self._end(item, "The verification failed: %s" % sas.cancel_reason, False)
        if item.sas_shown or sas.established_sas is None:
            return []
        item.sas_shown = True
        return [VerificationSas(item.tx_id, self._label(item.device_id), tuple(sas.get_emoji()), tuple(sas.get_decimals()))]

    async def _on_mac(self, event: nio.KeyVerificationMac) -> list[Event]:
        item, sas = self._items.get(event.transaction_id), self._sas(event.transaction_id)
        if item is None or sas is None:
            return []
        if sas.canceled:
            return self._end(item, "The verification failed: %s" % sas.cancel_reason, False)
        return await self._finish_if_verified(item)

    async def _finish_if_verified(self, item: _Item) -> list[Event]:
        sas = self._sas(item.tx_id)
        if sas is None or not sas.verified or item.done_sent:
            return []
        item.done_sent = True
        await self._send("m.key.verification.done", item.device_id, {"transaction_id": item.tx_id})
        return self._end(item, "Verified %s. Other sessions of your account will now trust this one "
                               "once they have checked the result." % self._label(item.device_id), True)

    def _on_cancel(self, event: nio.KeyVerificationCancel) -> list[Event]:
        item = self._items.get(event.transaction_id)
        if item is None:
            return []
        return self._end(item, "The other session cancelled the verification (%s)." % (event.reason or event.code), False)

    async def _expire(self) -> list[Event]:
        out: list[Event] = []
        now = time.monotonic()
        for item in list(self._items.values()):
            if now - item.created > VERIFICATION_TIMEOUT_S:
                await self._cancel(item, "m.timeout", "The verification timed out.")
                out.extend(self._end(item, "The verification timed out.", False))
        return out
