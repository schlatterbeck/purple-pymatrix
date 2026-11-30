"""Rooms as libpurple conversations (main thread only).

Layout:
- Every joined room except the chosen direct rooms is a *chat*: an entry in the
  buddy list (alias = room name, identity = room id) and, once opened, a chat
  conversation named by the room id (the buddy list alias becomes its title).
- One direct room per person is an *IM* with that person's Matrix ID; the person is also put in
  the buddy list (always offline: there is no presence) so that windows show their name.
- Rooms are opened when a message arrives or the user joins them from the
  buddy list. Closing a chat window does not leave the room.
"""
import traceback
from typing import Callable

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

from . import log
from .matrix_backend.events import Event, Line, Member, RoomGone, RoomState, SyncComplete
from .matrix_backend.rooms import OP_POWER_LEVEL, assign_im_rooms, diff_members

BLIST_GROUP = "Matrix"


class _Room:
    def __init__(self, state: RoomState) -> None:
        self.state = state
        self.chat_id: int | None = None
        self.shown: tuple[Member, ...] = ()  # what the open chat's user list currently contains


def _user_flags(member: Member) -> Pgi.ChatUserFlags:
    return Pgi.ChatUserFlags.OP if member.power_level >= OP_POWER_LEVEL else Pgi.ChatUserFlags.NONE


class RoomManager:
    def __init__(
        self,
        connection: Pgi.Connection,
        request_members: Callable[[str], None],
        on_synced: Callable[[], None],
    ) -> None:
        self._conn = connection
        self._request_members = request_members
        self._on_synced = on_synced
        self._rooms: dict[str, _Room] = {}
        self._chat_rooms: dict[int, str] = {}  # chat id -> room id
        self._next_chat_id = 1
        self._im_rooms: set[str] = set()
        self._last_ts: dict[str, int] = {}
        self._dirty = False

    # -- from the backend ------------------------------------------------------------
    def handle(self, batch: list[Event]) -> None:
        for event in batch:
            try:
                if isinstance(event, RoomState):
                    self._on_state(event, announce=True)
                elif isinstance(event, RoomGone):
                    self._on_gone(event.room_id)
                elif isinstance(event, Line):
                    self._on_line(event)
                elif isinstance(event, SyncComplete):
                    self._on_sync_complete()
            except GLib.Error as exc:
                log.warning("dropped %s: %s" % (type(event).__name__, exc.message))
            except Exception:
                log.error("failed to handle %s:\n%s" % (type(event).__name__, traceback.format_exc()))

    def apply_members(self, state: RoomState) -> None:
        """A full member list arrived for an open chat; no "entered the room" noise."""
        try:
            self._on_state(state, announce=False)
        except GLib.Error as exc:
            log.warning("dropped member list: %s" % exc.message)

    # -- from libpurple --------------------------------------------------------------
    def join_chat(self, ref: str) -> None:
        room = self._rooms.get(ref) or next((r for r in self._rooms.values() if r.state.alias == ref), None)
        if room is None or room.state.room_id in self._im_rooms:
            what = "is not a room you are in" if room is None else "is a direct conversation"
            self._conn.notify_error(
                "Join room", "Cannot open %s" % ref,
                "%s %s. Joining other rooms is not supported yet." % (ref, what),
            )
            self._conn.got_join_chat_failed(ref)
            return
        if room.chat_id is None:
            self._open_chat(room)

    def chat_left(self, chat_id: int) -> None:
        """The user closed the chat window. The room stays joined."""
        room_id = self._chat_rooms.pop(chat_id, None)
        if room_id in self._rooms:
            self._rooms[room_id].chat_id = None

    # -- state ------------------------------------------------------------------------
    def _on_state(self, state: RoomState, announce: bool) -> None:
        room = self._rooms.get(state.room_id)
        if room is None:
            self._rooms[state.room_id] = _Room(state)
        else:
            old, room.state = room.state, state
            if room.chat_id is not None:
                self._update_open_chat(room, old, announce)
        self._dirty = True

    def _on_gone(self, room_id: str) -> None:
        room = self._rooms.pop(room_id, None)
        if room is None:
            return
        if room.chat_id is not None:
            self._chat_rooms.pop(room.chat_id, None)
            self._conn.got_chat_left(room.chat_id)
        self._conn.blist_remove_chat(room_id)
        self._last_ts.pop(room_id, None)
        self._dirty = True

    def _reconcile(self) -> None:
        """Decide which rooms are IMs and bring the buddy list in line."""
        if not self._dirty:
            return
        self._dirty = False
        self._im_rooms = assign_im_rooms((r.state for r in self._rooms.values()), self._last_ts)
        for room_id, room in self._rooms.items():
            if room_id in self._im_rooms:
                self._conn.blist_remove_chat(room_id)
                self._conn.blist_set_buddy(room.state.peer_id, room.state.name, BLIST_GROUP)
            else:
                self._conn.blist_set_chat(room_id, room.state.name, BLIST_GROUP)

    def _on_sync_complete(self) -> None:
        self._dirty = True
        self._reconcile()
        # Chats of earlier sessions for rooms we are no longer in.
        self._conn.blist_prune_chats([rid for rid in self._rooms if rid not in self._im_rooms])
        self._conn.blist_prune_buddies(BLIST_GROUP, [self._rooms[rid].state.peer_id for rid in self._im_rooms])
        self._on_synced()

    # -- chats ------------------------------------------------------------------------
    def _open_chat(self, room: _Room) -> None:
        state = room.state
        chat_id = self._next_chat_id
        self._next_chat_id += 1
        room.chat_id = chat_id
        self._chat_rooms[chat_id] = state.room_id
        self._conn.got_joined_chat(chat_id, state.room_id)
        self._conn.chat_set_nick(chat_id, state.own_label)
        if state.topic:
            self._conn.chat_set_topic(chat_id, None, state.topic)
        for member in state.members:
            self._conn.chat_add_user(chat_id, member.label, _user_flags(member), False)
        room.shown = state.members
        if len(state.members) < state.joined_count:
            self._request_members(state.room_id)

    def _update_open_chat(self, room: _Room, old: RoomState, announce: bool) -> None:
        chat_id, state = room.chat_id, room.state
        if state.topic != old.topic:
            self._conn.chat_set_topic(chat_id, None, state.topic or None)
        added, removed, renamed = diff_members(room.shown, state.members)
        for member in removed:
            self._conn.chat_remove_user(chat_id, member.label, None)
        for before, after in renamed:
            self._conn.chat_rename_user(chat_id, before.label, after.label)
        for member in added:
            self._conn.chat_add_user(chat_id, member.label, _user_flags(member), announce)
        room.shown = state.members

    # -- messages ---------------------------------------------------------------------
    def _on_line(self, line: Line) -> None:
        room = self._rooms.get(line.room_id)
        if room is None:
            return
        if room.state.is_direct and line.ts_ms > self._last_ts.get(line.room_id, 0):
            self._last_ts[line.room_id] = line.ts_ms
            self._dirty = True
        self._reconcile()
        if line.room_id in self._im_rooms:
            self._im_line(room, line)
        else:
            self._chat_line(room, line)

    @staticmethod
    def _flags(line: Line) -> Pgi.MessageFlags:
        flags = Pgi.MessageFlags.SEND | Pgi.MessageFlags.REMOTE_SEND if line.own else Pgi.MessageFlags.RECV
        return flags | Pgi.MessageFlags.DELAYED if line.delayed else flags

    def _im_line(self, room: _Room, line: Line) -> None:
        peer, ts = room.state.peer_id, line.ts_ms // 1000
        if line.kind in ("system", "membership"):
            self._conn.im_write_system(peer, line.html, ts)
        else:
            self._conn.got_im(peer, line.html, self._flags(line), ts)

    def _chat_line(self, room: _Room, line: Line) -> None:
        if line.kind == "membership":
            return  # the user list shows joins and leaves
        if room.chat_id is None:
            self._open_chat(room)
        ts = line.ts_ms // 1000
        if line.kind == "system":
            self._conn.chat_write_system(room.chat_id, line.html, ts)
        else:
            who = room.state.own_label if line.own else line.sender_label
            self._conn.got_chat_in(room.chat_id, who, line.html, self._flags(line), ts)
