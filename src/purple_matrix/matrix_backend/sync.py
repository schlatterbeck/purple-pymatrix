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

from ..render.inbound import EventCache, RenderContext, render_event
from .errors import ErrorKind, MatrixError
from .events import Event, Line, RoomGone, RoomState, SyncComplete, Typing
from .rooms import NioRoomLabels, parse_direct, snapshot
from .session import error_from_exception

log = logging.getLogger(__name__)

SYNC_TIMEOUT_MS = 30_000
TIMELINE_LIMIT = 50
MEMBER_CAP = 500  # do not fetch the member list of bigger rooms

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
    ) -> None:
        self._client = client
        self._me = user_id
        self._device_id = device_id
        self._store = store
        self._deliver = deliver
        self._direct: dict[str, set[str]] = {}
        self._ctx = RenderContext(user_id, EventCache(), show_reactions)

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
                line = render_event(source, room_id, labels, self._ctx)  # always: keeps the quote cache warm
                if line is None or not show_lines:
                    continue
                # The homeserver tells the device that sent an event its transaction id, and nobody else:
                # such an event is something this client sent and already showed.
                if line.own and (source.get("unsigned") or {}).get("transaction_id"):
                    continue
                lines.append(dataclasses.replace(line, delayed=delayed))
            if not first:
                for ephemeral in info.ephemeral:
                    if isinstance(ephemeral, nio.TypingNoticeEvent):
                        typing.append(Typing(room_id, tuple(u for u in ephemeral.users if u != self._me)))

        touched = list(self._client.rooms) if direct_changed else list(resp.rooms.join)
        states = [snapshot(self._client.rooms[r], self._me, self._direct) for r in touched if r in self._client.rooms]
        gone = [RoomGone(room_id) for room_id in resp.rooms.leave]
        return [*states, *gone, *typing, *lines]

    async def fetch_members(self, room_id: str) -> RoomState | None:
        """The full member list of a (small) room, as a fresh snapshot."""
        room = self._client.rooms.get(room_id)
        if room is None or room.joined_count > MEMBER_CAP:
            return None
        resp = await self._client.joined_members(room_id)
        if isinstance(resp, nio.JoinedMembersError):
            return None
        return snapshot(room, self._me, self._direct)
