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
from .media import MediaFiles
from .retry import abort_on_resume, retry_while_offline
from .events import Event, Invite, Line, RoomGone, RoomState, SyncComplete, Typing
from .rooms import NioRoomLabels, parse_direct, snapshot
from .session import error_from_exception
from .verification import VerificationManager

log = logging.getLogger(__name__)

SYNC_TIMEOUT_MS = 30_000
TIMELINE_LIMIT = 50
MEMBER_CAP = 500  # do not fetch the member list of bigger rooms
UNDECRYPTED_CAP = 500  # events kept for a retry when their key arrives
KEY_REQUESTS_PER_SYNC = 50
HISTORY_TYPES = ["m.room.message", "m.room.encrypted", "m.sticker", "m.room.redaction"]
HISTORY_PAGES = 4

# Lazy-load members: the server only sends the members that matter for the timeline.
SYNC_FILTER = {
    "room": {"timeline": {"limit": TIMELINE_LIMIT}, "state": {"lazy_load_members": True}},
    "presence": {"not_types": ["*"]},
}

Deliver = Callable[[list[Event]], Awaitable[None]]

_SESSION_ENDED = ("M_UNKNOWN_TOKEN", "M_MISSING_TOKEN")


def _retryable(resp) -> MatrixError | None:
    """A /sync response that only means "not now": the homeserver is busy or its answer is garbage."""
    if not isinstance(resp, nio.SyncError):
        return None
    status = getattr(getattr(resp, "transport_response", None), "status", None)
    if resp.status_code == "M_LIMIT_EXCEEDED":
        return MatrixError(ErrorKind.NETWORK, "The homeserver is rate limiting this client")
    if resp.status_code is None or (status is not None and status >= 500):
        return MatrixError(ErrorKind.NETWORK, "The homeserver is not answering properly (%s)" % (status or "no JSON"))
    return None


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
        media: MediaFiles | None = None,
    ) -> None:
        self._client = client
        self._media = media
        self._me = user_id
        self._device_id = device_id
        self._store = store
        self._deliver = deliver
        self._direct: dict[str, set[str]] = {}
        self._ctx = RenderContext(user_id, EventCache(), show_reactions)
        self._verification = verification
        if verification is not None:
            verification.on_verified = lambda: asyncio.ensure_future(self.ask_again_for_keys())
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
            resp = await self._sync_request(token, first)
            if isinstance(resp, nio.SyncError):
                if first and token is not None and resp.status_code not in _SESSION_ENDED and _retryable(resp) is None:
                    log.warning("sync token rejected (%s); starting over", resp.status_code)
                    self._store.clear()
                    token = None
                    continue
                if resp.status_code in _SESSION_ENDED:
                    raise MatrixError(
                        ErrorKind.AUTHENTICATION_FAILED,
                        "Your session was ended by the homeserver (logged out elsewhere?). Reconnect to sign in again.")
                raise _retryable(resp) or MatrixError(ErrorKind.OTHER, "Sync failed: %s" % resp)
            # Without a token this is a fresh start: show the rooms, not their old messages.
            show_lines = not (first and token is None)
            batch = await self._process(resp, first, show_lines, delayed=first)
            try:
                await self._housekeeping(resp)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if error_from_exception(exc).kind is not ErrorKind.NETWORK:
                    raise
                log.warning("key housekeeping failed (%s); it is repeated after the next sync", exc)
            if self._verification is not None:
                batch.extend(await self._verification.handle(resp.to_device_events))
            if first:
                batch.append(SyncComplete())
            await self._deliver(batch)
            token = resp.next_batch
            self._store.save(self._me, self._device_id, token)
            first = False

    async def _sync_request(self, token: str | None, first: bool):
        """One /sync request. After the first one, short outages and a resume from suspend are survived."""

        def request():
            return self._client.sync(
                timeout=0 if first else SYNC_TIMEOUT_MS, sync_filter=SYNC_FILTER, since=token, full_state=first)

        if first:
            return await request()  # failing fast at connect time: libpurple reports it and reconnects
        return await retry_while_offline(
            lambda: abort_on_resume(request()), _retryable, describe_exception=error_from_exception)

    async def _load_direct(self) -> None:
        resp = await self._client.list_direct_rooms()
        if isinstance(resp, nio.DirectRoomsResponse):
            self._direct = parse_direct(resp.rooms)

    async def _process(self, resp: nio.SyncResponse, first: bool, show_lines: bool, delayed: bool) -> list[Event]:
        await self._fetch_media(
            getattr(event, "source", None) for info in resp.rooms.join.values() for event in info.timeline.events
        )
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
        invites = [self._invite(room_id, info) for room_id, info in resp.rooms.invite.items()]
        return [*states, *invites, *gone, *typing, *lines]

    async def _fetch_media(self, sources) -> None:
        """Download the attachments of the messages about to be shown, so that they can be shown at once."""
        if self._media is None:
            return
        wanted: dict[str, tuple[str | None, dict | None, str | None]] = {}
        for source in sources:
            content = source.get("content") if isinstance(source, dict) else None
            if not isinstance(content, dict):
                continue
            file = content.get("file") if isinstance(content.get("file"), dict) else None
            url = content.get("url") or (file.get("url") if file else None)
            if isinstance(url, str) and url.startswith("mxc://") and url not in self._ctx.media:
                name = content.get("filename") or content.get("body")
                info = content.get("info") if isinstance(content.get("info"), dict) else {}
                mimetype = info.get("mimetype")
                wanted[url] = (name if isinstance(name, str) else None, file,
                               mimetype if isinstance(mimetype, str) else None)
        if not wanted:
            return
        paths = await asyncio.gather(*(self._media.fetch(url, *args) for url, args in wanted.items()))
        for url, path in zip(wanted, paths):
            if path is not None:
                self._ctx.media[url] = path

    def _invite(self, room_id: str, info: nio.InviteInfo) -> Invite:
        """What an invitation tells about the room: the stripped state the server includes (nio keeps the
        member, name and alias events only)."""
        inviter = name = alias = None
        labels: dict[str, str] = {}
        is_direct = False
        for event in info.invite_state:
            if isinstance(event, nio.InviteMemberEvent):
                content = event.content or {}
                if isinstance(content.get("displayname"), str):
                    labels[event.state_key] = content["displayname"]
                if event.state_key == self._me and event.membership == "invite":
                    inviter, is_direct = event.sender, bool(content.get("is_direct"))
            elif isinstance(event, nio.InviteNameEvent):
                name = event.name or None
            elif isinstance(event, nio.InviteAliasEvent):
                alias = event.canonical_alias or None
        # Synapse leaves ``is_direct`` out of the stripped state; an unnamed room is what Element shows as a person.
        is_direct = is_direct or (name is None and alias is None)
        return Invite(room_id, inviter, labels.get(inviter) or inviter or "Somebody", name or alias, is_direct)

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
        if any(e.event_id == event.event_id for _room, e in self._undecrypted.get(event.session_id, ())):
            return  # seen already (every opened window loads the history again)
        log.info("cannot read event %s from %s (device %s, session %s) in %s",
                 event.event_id, event.sender, event.device_id, event.session_id, room_id)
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
        if keyed:
            log.info("keys for %d sessions arrived, %d of them for messages we could not read",
                     len(keyed), len(keyed & set(self._undecrypted)))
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
                    lines.append(dataclasses.replace(line, late=True))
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
        await self._request_wanted_keys()
        await client.send_to_device_messages()
        if client.should_upload_keys:
            await client.keys_upload()
        if client.should_query_keys:
            await client.keys_query()
        if client.should_claim_keys:
            await client.keys_claim(client.get_users_for_key_claiming())

    async def _request_wanted_keys(self) -> None:
        """Ask our other sessions for the keys of the events we could not read, once per session and run."""
        client = self._client
        if client.olm is None or not self._wanted_keys:
            return
        wanted, self._wanted_keys = self._wanted_keys, []
        asked = failed = 0
        for megolm in wanted:
            try:
                # A request of an earlier run (the nio store keeps them) may have been ignored because this
                # session was not verified yet: withdraw it, or nio refuses to ask again.
                old = client.olm.outgoing_key_requests.pop(megolm.session_id, None)
                if old is not None:
                    client.olm.store.remove_outgoing_key_request(old)
                    await client.to_device(old.as_cancellation(self._me, self._device_id))
                resp = await client.request_room_key(megolm)
                if isinstance(resp, nio.RoomKeyRequestError):
                    failed += 1
                    log.warning("the homeserver refused the key request for session %s: %s", megolm.session_id, resp)
                else:
                    asked += 1
                    log.info("asked for the key of session %s (written by %s, device %s) in %s",
                             megolm.session_id, megolm.sender, megolm.device_id, megolm.room_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failed += 1
                log.warning("could not ask for the key of session %s: %s", megolm.session_id, exc)
        log.info("asked our other sessions for the keys of %d megolm sessions (%d failed)", asked, failed)
        await client.send_to_device_messages()

    async def ask_again_for_keys(self) -> None:
        """A session of ours was just verified: the other sessions may now answer what they ignored before."""
        for session_id, waiting in list(self._undecrypted.items())[:UNDECRYPTED_CAP]:
            if len(self._wanted_keys) >= UNDECRYPTED_CAP:
                break
            self._wanted_keys.append(waiting[0][1])
        await self._request_wanted_keys()

    async def history(self, room_id: str, limit: int) -> list[Line]:
        """The newest ``limit`` messages of a room (oldest first), as delayed lines with their original times."""
        room = self._client.rooms.get(room_id)
        if room is None or limit <= 0:
            return []
        if len(room.users) < room.joined_count <= MEMBER_CAP:
            await self._client.joined_members(room_id)  # names of the people who wrote
        # Newest first, as the server sends them; edits are skipped (the history shows the original), so
        # more than one page may be needed.
        kept: list[dict] = []
        token = None
        for _ in range(HISTORY_PAGES):
            resp = await self._client.room_messages(room_id, start=token, limit=limit, message_filter={"types": HISTORY_TYPES})
            if isinstance(resp, nio.RoomMessagesError):
                raise MatrixError(ErrorKind.NETWORK, "Could not load the history: %s" % resp)
            for event in resp.chunk:
                if isinstance(event, nio.MegolmEvent) and self._client.olm is not None:
                    try:
                        event = self._client.decrypt_event(event)
                    except EncryptionError:
                        pass
                if isinstance(event, nio.MegolmEvent):
                    self._remember_undecrypted(room_id, event, True)  # asks our other sessions for the key
                source = getattr(event, "source", None)
                relates = (source.get("content") or {}).get("m.relates_to") if isinstance(source, dict) else None
                if isinstance(source, dict) and not (isinstance(relates, dict) and relates.get("rel_type") == "m.replace"):
                    kept.append(source)
            token = resp.end
            if len(kept) >= limit or not resp.chunk or not token:
                break
        await self._request_wanted_keys()
        await self._fetch_media(kept)
        labels = NioRoomLabels(room)
        # Not the live cache: old text must not replace edited text.
        ctx = RenderContext(self._me, EventCache(), self._ctx.show_reactions, self._ctx.media)
        lines: list[Line] = []
        for source in reversed(kept[:limit]):  # oldest first, so that replies can quote what they answer
            line = render_event(source, room_id, labels, ctx)
            if line is not None:
                lines.append(dataclasses.replace(line, delayed=True))
        return lines

    async def fetch_members(self, room_id: str) -> RoomState | None:
        """The full member list of a (small) room, as a fresh snapshot."""
        room = self._client.rooms.get(room_id)
        if room is None or room.joined_count > MEMBER_CAP:
            return None
        resp = await self._client.joined_members(room_id)
        if isinstance(resp, nio.JoinedMembersError):
            return None
        return snapshot(room, self._me, self._direct)
