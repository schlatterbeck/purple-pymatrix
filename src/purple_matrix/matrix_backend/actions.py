"""Things the user does in a room: send, set the topic, typing, read receipts.

No libpurple/PyGObject imports; runs on the asyncio thread.
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
import uuid

import nio
from nio.exceptions import EncryptionError

from ..render.outbound import Outgoing
from .session import error_from_exception

log = logging.getLogger(__name__)

TYPING_TIMEOUT_MS = 30_000
MAX_RATE_LIMIT_RETRIES = 2
MAX_RATE_LIMIT_WAIT_S = 10.0
DIRECT_WAIT_TRIES = 200
DIRECT_WAIT_S = 0.1


class SendError(Exception):
    """An action (sending, joining, leaving, ...) failed; ``message`` is meant for the user."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def describe_error(resp: nio.ErrorResponse) -> str:
    code = resp.status_code
    if code == "M_FORBIDDEN":
        return "You are not allowed to do this in this room."
    if code == "M_LIMIT_EXCEEDED":
        return "The homeserver is rate limiting you; try again in a moment."
    if code == "M_TOO_LARGE":
        return "The message is too large."
    if code == "M_NOT_FOUND":
        return "The room does not exist any more."
    if code in ("M_UNKNOWN_TOKEN", "M_MISSING_TOKEN"):
        return "Your session was invalidated; reconnect the account."
    if code is None:
        return "Unexpected response from the homeserver."
    return "%s: %s" % (code, resp.message)


class RoomActions:
    def __init__(self, client: nio.AsyncClient) -> None:
        self._client = client
        self._locks: dict[str, asyncio.Lock] = {}

    async def _request(self, make):
        """Run ``make()`` (a coroutine factory), waiting out short rate limits."""
        for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
            try:
                resp = await make()
            except asyncio.CancelledError:
                raise
            except (nio.LocalProtocolError, EncryptionError) as exc:
                raise SendError("The message could not be encrypted: %s" % exc) from exc
            except Exception as exc:
                raise SendError(error_from_exception(exc).message) from exc
            if isinstance(resp, nio.ErrorResponse) and resp.status_code == "M_LIMIT_EXCEEDED":
                wait = (resp.retry_after_ms or 1000) / 1000
                if attempt < MAX_RATE_LIMIT_RETRIES and wait <= MAX_RATE_LIMIT_WAIT_S:
                    await asyncio.sleep(wait)
                    continue
            return resp
        raise AssertionError("unreachable")

    def _joined_room(self, room_id: str) -> nio.MatrixRoom:
        room = self._client.rooms.get(room_id)
        if room is None:
            raise SendError("You are not in this room any more.")
        return room

    async def send_message(self, room_id: str, message: Outgoing) -> str:
        """Send a message; returns its event id. Messages of one room are sent in call order."""
        if self._joined_room(room_id).encrypted and self._client.olm is None:
            raise SendError(
                "This room is end-to-end encrypted, but there is no encryption key store for this account, "
                "so nothing was sent."
            )
        content = {"msgtype": "m.emote" if message.emote else "m.text", "body": message.body}
        if message.formatted_body is not None:
            content["format"] = "org.matrix.custom.html"
            content["formatted_body"] = message.formatted_body
        txn_id = uuid.uuid4().hex

        async def send():
            # Somebody who just joined or was just invited has to be known before the key goes out, or their
            # sessions cannot read what we send now. (The sync loop queries too, but not before this runs.)
            if self._client.olm is not None and self._client.should_query_keys:
                await self._client.keys_query()
            # Sessions nobody verified still get the keys (like Element); they are, after all, the
            # recipients' own devices.
            return await self._client.room_send(
                room_id, "m.room.message", content, tx_id=txn_id, ignore_unverified_devices=True)

        async with self._locks.setdefault(room_id, asyncio.Lock()):
            resp = await self._request(send)
        if not isinstance(resp, nio.RoomSendResponse):
            raise SendError(describe_error(resp))
        return resp.event_id

    async def join_room(self, ref: str) -> str:
        """Join a room by ID or alias (also accepts an invitation); returns the room id."""
        resp = await self._request(lambda: self._client.join(ref))
        if isinstance(resp, nio.JoinResponse):
            return resp.room_id
        if resp.status_code == "M_NOT_FOUND":
            raise SendError("There is no such room, or the server could not find it.")
        if resp.status_code == "M_FORBIDDEN":
            raise SendError("You are not allowed to join this room (it may need an invitation, or you were banned).")
        raise SendError(describe_error(resp))

    async def leave_room(self, room_id: str) -> None:
        """Leave a room, or decline an invitation, and forget it."""
        resp = await self._request(lambda: self._client.room_leave(room_id))
        if not isinstance(resp, nio.RoomLeaveResponse):
            raise SendError(describe_error(resp))
        try:
            await self._client.room_forget(room_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("forgetting the room failed", exc_info=True)

    async def start_direct(self, user_id: str) -> str:
        """Create a direct room with ``user_id`` (encrypted when we can) and file it in ``m.direct``.

        Returns once our own sync knows the room and the invited person in it, so that the first message
        can follow at once and is encrypted for them too."""
        state = []
        if self._client.olm is not None:
            state.append({"type": "m.room.encryption", "state_key": "", "content": {"algorithm": "m.megolm.v1.aes-sha2"}})
        resp = await self._request(lambda: self._client.room_create(
            is_direct=True, invite=[user_id], preset=nio.RoomPreset.trusted_private_chat, initial_state=state))
        if not isinstance(resp, nio.RoomCreateResponse):
            if resp.status_code in ("M_NOT_FOUND", "M_FORBIDDEN"):
                raise SendError("%s cannot be invited: %s" % (user_id, resp.message or resp.status_code))
            raise SendError(describe_error(resp))
        await self.mark_direct(user_id, resp.room_id)
        for _ in range(DIRECT_WAIT_TRIES):
            room = self._client.rooms.get(resp.room_id)
            if room is not None and user_id in room.users:
                return resp.room_id
            await asyncio.sleep(DIRECT_WAIT_S)
        raise SendError("The conversation was created, but the server did not report it in time.")

    async def mark_direct(self, user_id: str, room_id: str) -> None:
        """Add the room to the account data ``m.direct`` (best effort: without it the room still works as an IM)."""
        try:
            current = await self._client.list_direct_rooms()
            mapping = {k: list(v) for k, v in current.rooms.items()} if isinstance(current, nio.DirectRoomsResponse) else {}
            mapping.setdefault(user_id, []).append(room_id)
            path = "/_matrix/client/v3/user/%s/account_data/m.direct" % urllib.parse.quote(self._client.user_id, safe="")
            resp = await self._client.send(
                "PUT", path, json.dumps(mapping),
                headers={"Authorization": "Bearer " + self._client.access_token, "Content-Type": "application/json"})
            if resp.status != 200:
                log.warning("could not update m.direct: HTTP %s", resp.status)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("could not update m.direct", exc_info=True)

    async def set_topic(self, room_id: str, topic: str) -> None:
        self._joined_room(room_id)
        resp = await self._request(lambda: self._client.room_put_state(room_id, "m.room.topic", {"topic": topic}))
        if not isinstance(resp, nio.RoomPutStateResponse):
            raise SendError(describe_error(resp))

    async def set_typing(self, room_id: str, typing: bool) -> None:
        """Best effort: a lost typing notice is not worth bothering the user."""
        try:
            await self._client.room_typing(room_id, typing, TYPING_TIMEOUT_MS)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("typing notice failed", exc_info=True)

    async def send_receipt(self, room_id: str, event_id: str) -> None:
        """Best effort, like typing."""
        try:
            await self._client.update_receipt_marker(room_id, event_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("read receipt failed", exc_info=True)
