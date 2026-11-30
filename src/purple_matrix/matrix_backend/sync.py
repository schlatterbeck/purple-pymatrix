"""The sync loop: homeserver -> events for the libpurple side. No libpurple/PyGObject imports."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import time
from pathlib import Path
from typing import Awaitable, Callable

import nio
from nio.exceptions import EncryptionError

from ..render.inbound import EventCache, RenderContext, render_event
from .errors import ErrorKind, MatrixError
from .events import Event, Line, RoomGone, RoomState, SyncComplete, Typing
from .rooms import NioRoomLabels, parse_direct, snapshot
from .session import error_from_exception
from .verification import VerificationManager

log = logging.getLogger(__name__)

SYNC_TIMEOUT_MS = 30_000
TIMELINE_LIMIT = 50
MEMBER_CAP = 500  # do not fetch the member list of bigger rooms
UNDECRYPTED_CAP = 500  # events kept for a retry when their key arrives
KEY_REQUESTS_PER_SYNC = 20

# Lazy-load members: the server only sends the members that matter for the timeline.
SYNC_FILTER = {
    "room": {"timeline": {"limit": TIMELINE_LIMIT}, "state": {"lazy_load_members": True}},
    "presence": {"not_types": ["*"]},
}

Deliver = Callable[[list[Event]], Awaitable[None]]


class StateStore:
    """The sync token, saved after the events of that sync were delivered.

    A token is only valid for the user and device it was issued to.
    """

    def __init__(self, directory: Path) -> None:
        self._path = directory / "state.json"

    def load(self, user_id: str, device_id: str) -> str | None:
        try:
            data = json.loads(self._path.read_text())
        except (OSError, ValueError):
            return None
        if data.get("user_id") == user_id and data.get("device_id") == device_id:
            token = data.get("next_batch")
            return token if isinstance(token, str) and token else None
        return None

    def save(self, user_id: str, device_id: str, next_batch: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"user_id": user_id, "device_id": device_id, "next_batch": next_batch}))
        os.replace(tmp, self._path)

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


class SyncLoop:
    def __init__(
        self,
        client: nio.AsyncClient,
        user_id: str,
        device_id: str,
        store: StateStore,
        deliver: Deliver,
        show_reactions: bool = True,
        verification: VerificationManager | None = None,
    ) -> None:
        self._client = client
        self._me = user_id
        self._device_id = device_id
        self._store = store
        self._deliver = deliver
        self._direct: dict[str, set[str]] = {}
        self._ctx = RenderContext(user_id, EventCache(), show_reactions)
        self._verification = verification
        # End-to-end encryption: events we could not decrypt yet, by megolm session.
        self._undecrypted: dict[str, list[tuple[str, nio.MegolmEvent]]] = {}
        self._undecrypted_count = 0
        self._requested_sessions: set[str] = set()
        self._wanted_keys: list[nio.MegolmEvent] = []

    async def run(self) -> None:
        """Sync until cancelled. Raises ``MatrixError``; libpurple then reconnects."""
        try:
            await self._run()
        except (MatrixError, asyncio.CancelledError):
            raise
        except Exception as exc:
            log.debug("sync failed", exc_info=True)
            raise error_from_exception(exc) from exc

    async def _run(self) -> None:
        token = self._store.load(self._me, self._device_id)
        await self._load_direct()
        first = True
        while True:
            resp = await self._client.sync(
                timeout=0 if first else SYNC_TIMEOUT_MS, sync_filter=SYNC_FILTER, since=token, full_state=first
            )
            if isinstance(resp, nio.SyncError):
                if first and token is not None and resp.status_code not in ("M_UNKNOWN_TOKEN", "M_LIMIT_EXCEEDED", None):
                    log.warning("sync token rejected (%s); starting over", resp.status_code)
                    self._store.clear()
                    token = None
                    continue
                raise MatrixError(ErrorKind.NETWORK, "Sync failed: %s" % resp)
            # Without a token this is a fresh start: show the rooms, not their old messages.
            show_lines = not (first and token is None)
            batch = self._process(resp, first, show_lines, delayed=first)
            await self._housekeeping(resp)
            if self._verification is not None:
                batch.extend(await self._verification.handle(resp.to_device_events))
            if first:
                batch.append(SyncComplete())
            await self._deliver(batch)
            token = resp.next_batch
            self._store.save(self._me, self._device_id, token)
            first = False

    async def _load_direct(self) -> None:
        resp = await self._client.list_direct_rooms()
        if isinstance(resp, nio.DirectRoomsResponse):
            self._direct = parse_direct(resp.rooms)

    def _process(self, resp: nio.SyncResponse, first: bool, show_lines: bool, delayed: bool) -> list[Event]:
        direct_changed = first
        for account_event in resp.account_data_events:
            if getattr(account_event, "type", None) == "m.direct":
                self._direct = parse_direct(getattr(account_event, "content", None) or {})
                direct_changed = True

        lines: list[Line] = []
        typing: list[Typing] = []
        for room_id, info in resp.rooms.join.items():
            room = self._client.rooms.get(room_id)
            if room is None:
                continue
            labels = NioRoomLabels(room)
            if show_lines and delayed and info.timeline.limited:
                lines.append(Line(
                    room_id, int(time.time() * 1000), "gap-" + resp.next_batch, "system", None, None,
                    "Some messages may be missing: more arrived while you were offline than can be shown.",
                    False, True,
                ))
            for event in info.timeline.events:
                source = getattr(event, "source", None)
                if not isinstance(source, dict):
                    continue
                if isinstance(event, nio.MegolmEvent):
                    self._remember_undecrypted(room_id, event, show_lines)
                line = self._render(source, room_id, labels, show_lines, delayed)
                if line is not None:
                    lines.append(line)
            if not first:
                for ephemeral in info.ephemeral:
                    if isinstance(ephemeral, nio.TypingNoticeEvent):
                        typing.append(Typing(room_id, tuple(u for u in ephemeral.users if u != self._me)))

        lines.extend(self._decrypt_late(resp))  # a key arrives in a sync that has no room in it
        touched = list(self._client.rooms) if direct_changed else list(resp.rooms.join)
        states = [snapshot(self._client.rooms[r], self._me, self._direct) for r in touched if r in self._client.rooms]
        gone = [RoomGone(room_id) for room_id in resp.rooms.leave]
        return [*states, *gone, *typing, *lines]

    def _render(self, source: dict, room_id: str, labels, show_lines: bool, delayed: bool) -> Line | None:
        line = render_event(source, room_id, labels, self._ctx)  # always: keeps the quote cache warm
        if line is None or not show_lines:
            return None
        # The homeserver tells the device that sent an event its transaction id, and nobody else:
        # such an event is something this client sent and already showed.
        if line.own and (source.get("unsigned") or {}).get("transaction_id"):
            return None
        return dataclasses.replace(line, delayed=delayed)

    # -- end-to-end encryption -----------------------------------------------------------
    def _remember_undecrypted(self, room_id: str, event: nio.MegolmEvent, show_lines: bool) -> None:
        """Keep an event we cannot read yet; ask the sender's device (and our other devices) for the key."""
        if not show_lines:
            return
        if self._undecrypted_count >= UNDECRYPTED_CAP:
            oldest = next(iter(self._undecrypted))
            self._undecrypted_count -= len(self._undecrypted.pop(oldest))
        self._undecrypted.setdefault(event.session_id, []).append((room_id, event))
        self._undecrypted_count += 1
        if event.session_id not in self._requested_sessions and len(self._wanted_keys) < KEY_REQUESTS_PER_SYNC:
            self._requested_sessions.add(event.session_id)
            self._wanted_keys.append(event)

    def _decrypt_late(self, resp: nio.SyncResponse) -> list[Line]:
        """Events that were unreadable before and whose key arrived in this sync."""
        keyed = {
            e.session_id for e in resp.to_device_events if isinstance(e, (nio.RoomKeyEvent, nio.ForwardedRoomKeyEvent))
        }
        lines: list[Line] = []
        for session_id in keyed & set(self._undecrypted):
            still_locked = []
            for room_id, megolm in self._undecrypted.pop(session_id):
                self._undecrypted_count -= 1
                room = self._client.rooms.get(room_id)
                try:
                    event = self._client.decrypt_event(megolm)
                except EncryptionError:
                    event = None
                source = getattr(event, "source", None)
                if room is None or isinstance(event, nio.MegolmEvent) or not isinstance(source, dict):
                    still_locked.append((room_id, megolm))
                    continue
                line = self._render(source, room_id, NioRoomLabels(room), True, True)
                if line is not None:
                    lines.append(line)
            if still_locked:
                self._undecrypted[session_id] = still_locked
                self._undecrypted_count += len(still_locked)
        return lines

    async def _housekeeping(self, resp: nio.SyncResponse) -> None:
        """What nio's ``sync_forever`` does between syncs: keys in, keys out, to-device messages out."""
        client = self._client
        if client.olm is None:
            return
        # nio answers key requests of our own sessions by itself; the ones from sessions we have not
        # verified wait. Whenever one has been verified (for example just now), the key goes out.
        # Requests of other people's sessions are never answered.
        for event in resp.to_device_events:
            if isinstance(event, nio.RoomKeyRequestCancellation):
                client.cancel_key_share(event)
        for waiting in list(client.olm.key_request_from_untrusted.values()):
            client.continue_key_share(waiting)
        wanted, self._wanted_keys = self._wanted_keys, []
        for megolm in wanted:
            await client.request_room_key(megolm)
        await client.send_to_device_messages()
        if client.should_upload_keys:
            await client.keys_upload()
        if client.should_query_keys:
            await client.keys_query()
        if client.should_claim_keys:
            await client.keys_claim(client.get_users_for_key_claiming())

    async def fetch_members(self, room_id: str) -> RoomState | None:
        """The full member list of a (small) room, as a fresh snapshot."""
        room = self._client.rooms.get(room_id)
        if room is None or room.joined_count > MEMBER_CAP:
            return None
        resp = await self._client.joined_members(room_id)
        if isinstance(resp, nio.JoinedMembersError):
            return None
        return snapshot(room, self._me, self._direct)
