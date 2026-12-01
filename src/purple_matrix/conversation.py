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
from collections import OrderedDict
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

import time

from . import log
from .matrix_backend.events import Event, Invite, Line, Member, RoomGone, RoomState, SyncComplete, Typing
from .matrix_backend.rooms import OP_POWER_LEVEL, assign_im_rooms, diff_members
from .render.html import escape
from .render.inbound import snippet
from .render.outbound import convert_outgoing

ENCRYPTED_NOTICE = "Messages in this room are end-to-end encrypted."
TYPING_NOTICE_SECONDS = 30  # libpurple clears a typing notice after this long unless refreshed

BLIST_GROUP = "Matrix"
LIVE_IDS_KEPT = 200  # events shown live that history must not show a second time


class _Room:
    def __init__(self, state: RoomState) -> None:
        self.state = state
        self.chat_id: int | None = None
        self.shown: tuple[Member, ...] = ()  # what the open chat's user list currently contains
        self.last_incoming: str | None = None  # newest message of somebody else that was shown
        self.receipted: str | None = None  # newest event we sent a read receipt for
        self.peer_typing = False
        self.encryption_announced = False
        self.history_requested = False
        self.history_pending = False  # live lines wait until the history is shown, so that the order is right
        self.pending: list[Line] = []
        self.history_ids: set[str] = set()  # events shown by the history of the open window
        self.live_ids: OrderedDict[str, None] = OrderedDict()


def _user_flags(member: Member) -> Pgi.ChatUserFlags:
    return Pgi.ChatUserFlags.OP if member.power_level >= OP_POWER_LEVEL else Pgi.ChatUserFlags.NONE


class RoomManager:
    def __init__(
        self,
        connection: Pgi.Connection,
        request_members: Callable[[str], None],
        on_synced: Callable[[], None],
        request_history: Callable[[str], bool],
    ) -> None:
        self._conn = connection
        self._request_members = request_members
        self._on_synced = on_synced
        self._request_history = request_history
        self._invites: dict[str, Invite] = {}
        self._open_when_known: set[str] = set()  # rooms the user joined that sync has not reported yet
        self._prune_buddies = False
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
                elif isinstance(event, Invite):
                    self._on_invite(event)
                elif isinstance(event, RoomGone):
                    self._on_gone(event.room_id)
                elif isinstance(event, Line):
                    self._on_line(event)
                elif isinstance(event, Typing):
                    self._on_typing(event)
                elif isinstance(event, SyncComplete):
                    self._on_sync_complete()
            except GLib.Error as exc:
                log.warning("dropped %s: %s" % (type(event).__name__, exc.message))
            except Exception:
                log.error("failed to handle %s:\n%s" % (type(event).__name__, traceback.format_exc()))
        try:
            self._reconcile()
            self._open_joined()
        except GLib.Error as exc:
            log.warning("dropped a room update: %s" % exc.message)

    def apply_members(self, state: RoomState) -> None:
        """A full member list arrived for an open chat; no "entered the room" noise."""
        try:
            self._on_state(state, announce=False)
        except GLib.Error as exc:
            log.warning("dropped member list: %s" % exc.message)

    # -- from libpurple --------------------------------------------------------------
    def join_chat(self, ref: str) -> bool:
        """Open the chat of a room we are in. ``False``: we are not in it (the caller joins it)."""
        room = self._rooms.get(ref) or next((r for r in self._rooms.values() if r.state.alias == ref), None)
        if room is None:
            return False
        if room.state.room_id in self._im_rooms:
            self.join_failed(ref, "%s is a direct conversation: open it from the buddy list." % ref)
        elif room.chat_id is None:
            self._open_chat(room)
        return True

    def join_failed(self, ref: str, reason: str) -> None:
        self._conn.notify_error("Join room", "Cannot open %s" % ref, reason)
        self._conn.got_join_chat_failed(ref)

    def joined(self, room_id: str) -> None:
        """The user joined a room (or accepted an invitation); its chat opens as soon as sync reports it."""
        self._invites.pop(room_id, None)
        self._open_when_known.add(room_id)
        self._open_joined()

    def invite(self, room_id: str) -> Invite | None:
        return self._invites.get(room_id)

    def take_invite(self, room_id: str) -> Invite | None:
        return self._invites.pop(room_id, None)

    def title(self, room_id: str) -> str:
        room = self._rooms.get(room_id)
        return room.state.name if room is not None else room_id

    def announce_new_direct(self, who: str) -> None:
        self._conn.im_write_system(
            who, "%s has been invited. They see your messages once they accept." % escape(who),
            Pgi.MessageFlags.NONE, int(time.time()))

    def im_closed(self, who: str) -> None:
        """The window of the IM with ``who`` was closed: opening it again shows the history again."""
        room_id = self.im_room(who)
        if room_id is not None:
            room = self._rooms[room_id]
            room.history_requested = room.history_pending = False
            room.pending = []

    def im_opened(self, who: str) -> None:
        """libpurple created the IM conversation with ``who`` (a window may have opened)."""
        room_id = self.im_room(who)
        if room_id is not None:
            self._ask_history(self._rooms[room_id])

    def chat_left(self, chat_id: int) -> None:
        """The user closed the chat window. The room stays joined."""
        room_id = self._chat_rooms.pop(chat_id, None)
        if room_id in self._rooms:
            self._rooms[room_id].chat_id = None
            self._rooms[room_id].history_requested = False
            self._rooms[room_id].history_pending = False
            self._rooms[room_id].pending = []

    # -- what the user does -----------------------------------------------------------
    def im_room(self, who: str) -> str | None:
        """The direct room behind the IM conversation with ``who``."""
        wanted = who.lower()
        for room_id in self._im_rooms:
            peer = self._rooms[room_id].state.peer_id
            if peer is not None and peer.lower() == wanted:
                return room_id
        return None

    def chat_room(self, chat_id: int) -> str | None:
        return self._chat_rooms.get(chat_id)

    def conversation_room(self, is_chat: bool, name: str) -> str | None:
        return name if is_chat and name in self._rooms else (None if is_chat else self.im_room(name))

    def echo_chat(self, chat_id: int, html: str) -> None:
        """libpurple does not echo what the user sends to a chat; the protocol has to."""
        room = self._rooms[self._chat_rooms[chat_id]]
        self._conn.got_chat_in(chat_id, room.state.own_label, html, Pgi.MessageFlags.SEND, int(time.time()))

    def send_failed(self, room_id: str | None, html: str, reason: str, who: str | None = None) -> None:
        """Tell the user in the conversation that something they did was not carried out."""
        text = "Not delivered \u201c%s\u201d: %s" % (escape(snippet(convert_outgoing(html).body)), escape(reason))
        now = int(time.time())
        try:
            room = self._rooms.get(room_id) if room_id else None
            if room is not None and room.chat_id is not None:
                self._conn.chat_write_system(room.chat_id, text, Pgi.MessageFlags.ERROR, now)
            elif room is not None and room_id in self._im_rooms:
                self._conn.im_write_system(room.state.peer_id, text, Pgi.MessageFlags.ERROR, now)
            elif who is not None:
                self._conn.im_write_system(who, text, Pgi.MessageFlags.ERROR, now)
        except GLib.Error as exc:
            log.warning("could not report a failure: %s" % exc.message)

    def take_receipt(self, room_id: str) -> str | None:
        """The event a read receipt should be sent for now, if any."""
        room = self._rooms.get(room_id)
        if room is None or room.last_incoming is None or room.last_incoming == room.receipted:
            return None
        room.receipted = room.last_incoming
        return room.receipted

    # -- state ------------------------------------------------------------------------
    def _on_state(self, state: RoomState, announce: bool) -> None:
        room = self._rooms.get(state.room_id)
        if room is None:
            self._rooms[state.room_id] = _Room(state)
            self._invites.pop(state.room_id, None)
        else:
            old, room.state = room.state, state
            if room.chat_id is not None:
                self._update_open_chat(room, old, announce)
        self._dirty = True

    def _on_invite(self, invite: Invite) -> None:
        if invite.room_id in self._invites or invite.room_id in self._rooms:
            return
        self._invites[invite.room_id] = invite
        if invite.is_direct:
            name, text = invite.inviter_label, "A private conversation: accepting opens it, declining refuses it."
        else:
            name = invite.name or "a room"
            text = "Accepting joins the room, declining refuses the invitation."
        self._conn.got_chat_invite(name, invite.inviter_label, text, invite.room_id)

    def _on_gone(self, room_id: str) -> None:
        self._invites.pop(room_id, None)
        room = self._rooms.pop(room_id, None)
        if room is None:
            return
        if room.chat_id is not None:
            self._chat_rooms.pop(room.chat_id, None)
            self._conn.got_chat_left(room.chat_id)
        self._conn.blist_remove_chat(room_id)
        self._last_ts.pop(room_id, None)
        self._prune_buddies = True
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
        if self._prune_buddies:  # a room was left: its person may no longer be an IM
            self._prune_buddies = False
            self._conn.blist_prune_buddies(BLIST_GROUP, [self._rooms[rid].state.peer_id for rid in self._im_rooms])

    def _open_joined(self) -> None:
        for room_id in list(self._open_when_known):
            room = self._rooms.get(room_id)
            if room is None:
                continue
            self._open_when_known.discard(room_id)
            if room_id not in self._im_rooms and room.chat_id is None:
                self._open_chat(room)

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
        if state.encrypted:
            room.encryption_announced = True
            self._conn.chat_write_system(chat_id, ENCRYPTED_NOTICE, Pgi.MessageFlags.NONE, int(time.time()))
        self._conn.chat_set_nick(chat_id, state.own_label)
        if state.topic:
            self._conn.chat_set_topic(chat_id, None, state.topic)
        for member in state.members:
            self._conn.chat_add_user(chat_id, member.label, _user_flags(member), False)
        room.shown = state.members
        if len(state.members) < state.joined_count:
            self._request_members(state.room_id)
        self._ask_history(room)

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

    # -- typing and messages ------------------------------------------------------------
    def _on_typing(self, event: Typing) -> None:
        room = self._rooms.get(event.room_id)
        if room is None or event.room_id not in self._im_rooms:
            return  # libpurple 2 only knows typing notices in IMs
        typing = room.state.peer_id in event.user_ids
        if typing == room.peer_typing:
            return
        room.peer_typing = typing
        if typing:
            self._conn.got_typing(room.state.peer_id, TYPING_NOTICE_SECONDS, Pgi.TypingState.TYPING)
        else:
            self._conn.got_typing_stopped(room.state.peer_id)

    def _on_line(self, line: Line) -> None:
        room = self._rooms.get(line.room_id)
        if room is None:
            return
        if line.event_id in room.history_ids:
            return  # the window's history already showed it
        if line.late and room.chat_id is None and line.room_id not in self._im_rooms:
            return  # a message that became readable after its window was closed: no window for it
        room.live_ids[line.event_id] = None
        if len(room.live_ids) > LIVE_IDS_KEPT:
            room.live_ids.popitem(last=False)
        if not line.own and line.kind in ("message", "emote", "notice"):
            room.last_incoming = line.event_id
            room.peer_typing = False  # libpurple clears the notice when the message arrives
        if room.state.is_direct and line.ts_ms > self._last_ts.get(line.room_id, 0):
            self._last_ts[line.room_id] = line.ts_ms
            self._dirty = True
        self._reconcile()
        if line.room_id in self._im_rooms:
            self.announce_im_encryption(line.room_id)
            self._ask_history(room)
        elif line.kind != "membership" and room.chat_id is None:
            self._open_chat(room)
        if room.history_pending:
            room.pending.append(line)
        else:
            self._write_line(room, line)

    def _write_line(self, room: _Room, line: Line) -> None:
        """Show one line; a downloaded attachment is linked, and an image is also shown inline."""
        html, image_id = self._line_html(line)
        try:
            if room.state.room_id in self._im_rooms:
                self._im_line(room, line, html)
            else:
                self._chat_line(room, line, html)
        finally:
            if image_id:
                try:
                    self._conn.release_image(image_id)  # the conversation holds its own reference
                except GLib.Error as exc:
                    log.warning("could not release image %d: %s" % (image_id, exc.message))

    def _line_html(self, line: Line) -> tuple[str, int]:
        """The HTML for a line and, for an image shown inline, the image id to release after writing it."""
        attachment = line.attachment
        if attachment is None:
            return line.html, 0
        link = '<a href="%s">%s</a>' % (escape(Path(attachment.path).as_uri()), escape(attachment.name))
        if not attachment.is_image:
            return link, 0
        try:
            image_id = self._conn.add_image(attachment.path)
        except GLib.Error as exc:
            log.warning("could not show %s inline: %s" % (attachment.path, exc.message))
            return link, 0
        if not image_id:
            return link, 0
        return '<img id="%d"> %s' % (image_id, link), image_id

    @staticmethod
    def _flags(line: Line) -> Pgi.MessageFlags:
        flags = Pgi.MessageFlags.SEND | Pgi.MessageFlags.REMOTE_SEND if line.own else Pgi.MessageFlags.RECV
        return flags | Pgi.MessageFlags.DELAYED if line.delayed else flags

    def announce_im_encryption(self, room_id: str) -> None:
        """Once per session, tell the user that an IM is encrypted (chats say so when they open)."""
        room = self._rooms.get(room_id)
        if room is None or not room.state.encrypted or room.encryption_announced:
            return
        room.encryption_announced = True
        self._conn.im_write_system(room.state.peer_id, ENCRYPTED_NOTICE, Pgi.MessageFlags.NONE, int(time.time()))

    # -- history ------------------------------------------------------------------------
    def _ask_history(self, room: _Room) -> None:
        if room.history_requested:
            return
        room.history_requested = True
        room.history_ids.clear()
        room.history_pending = self._request_history(room.state.room_id)

    def show_history(self, room_id: str, lines: list[Line]) -> None:
        """Older messages of a room, shown in the window that just opened (the newest line last), followed
        by what arrived while they were loading. Called with no lines when loading failed."""
        room = self._rooms.get(room_id)
        if room is None or not room.history_pending:
            return  # the room or the window is gone
        room.history_pending = False
        waiting, room.pending = room.pending, []
        try:
            for line in lines:
                if line.event_id in room.live_ids or line.event_id in room.history_ids:
                    continue
                if not line.undecrypted:  # a placeholder is replaced by the real line if its key arrives
                    room.history_ids.add(line.event_id)
                self._write_line(room, line)
            for line in waiting:
                if line.event_id not in room.history_ids:
                    self._write_line(room, line)
        except GLib.Error as exc:
            log.warning("dropped history of %s: %s" % (room_id, exc.message))

    def _im_line(self, room: _Room, line: Line, html: str) -> None:
        self.announce_im_encryption(room.state.room_id)
        peer, ts = room.state.peer_id, line.ts_ms // 1000
        if line.kind in ("system", "membership"):
            self._conn.im_write_system(peer, html, Pgi.MessageFlags.NONE, ts)
        elif line.own:
            # Ours (history or another device): serv_got_im() would mark it received and Pidgin would
            # show it in the "somebody else" colour.
            self._conn.im_write(peer, room.state.own_label, html, self._flags(line), ts)
        else:
            self._conn.got_im(peer, html, self._flags(line), ts)

    def _chat_line(self, room: _Room, line: Line, html: str) -> None:
        if line.kind == "membership":
            return  # the user list shows joins and leaves
        ts = line.ts_ms // 1000
        if line.kind == "system":
            self._conn.chat_write_system(room.chat_id, html, Pgi.MessageFlags.NONE, ts)
        else:
            who = room.state.own_label if line.own else line.sender_label
            self._conn.got_chat_in(room.chat_id, who, html, self._flags(line), ts)
