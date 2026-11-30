"""Room snapshots and how rooms are laid out in libpurple. No libpurple/PyGObject imports."""
from __future__ import annotations

from typing import Iterable, Mapping, Sequence

import nio

from .events import Member, RoomState

OP_POWER_LEVEL = 50  # moderators and above get an operator badge


class NioRoomLabels:
    """User names as nio resolves them (display names, disambiguated on clashes)."""

    def __init__(self, room: nio.MatrixRoom) -> None:
        self._room = room

    def user_label(self, user_id: str) -> str:
        return self._room.user_name(user_id) or user_id


def parse_direct(content: Mapping) -> dict[str, set[str]]:
    """``m.direct`` content (``{user_id: [room_id, ...]}``) -> ``{room_id: {user_id, ...}}``."""
    rooms: dict[str, set[str]] = {}
    for user_id, room_ids in content.items():
        if isinstance(room_ids, list):
            for room_id in room_ids:
                if isinstance(room_id, str):
                    rooms.setdefault(room_id, set()).add(user_id)
    return rooms


def snapshot(room: nio.MatrixRoom, me: str, direct: Mapping[str, set[str]]) -> RoomState:
    peer = None
    explicit = sorted(p for p in direct.get(room.room_id, ()) if p != me)
    if explicit:
        peer = explicit[0]
    elif not room.name and not room.canonical_alias and room.joined_count + room.invited_count == 2:
        others = sorted(set(room.users) - {me})  # nio keeps invited users in `users` too
        if len(others) == 1:
            peer = others[0]
    labels = NioRoomLabels(room)
    name = room.display_name
    if peer is not None and not room.named_room_name():
        # nio names a direct room after the people in it; once the other person left, or while their member
        # event is not loaded yet, that is "Empty Room". The person is what the conversation is with.
        name = labels.user_label(peer)
    members = tuple(
        Member(user.user_id, labels.user_label(user.user_id), user.power_level)
        for user in room.users.values()
        if not user.invited
    )
    return RoomState(
        room_id=room.room_id,
        name=name,
        topic=room.topic or "",
        alias=room.canonical_alias,
        is_direct=peer is not None,
        peer_id=peer,
        members=members,
        joined_count=room.joined_count,
        own_label=labels.user_label(me),
        encrypted=room.encrypted,
    )


def assign_im_rooms(states: Iterable[RoomState], last_ts: Mapping[str, int]) -> set[str]:
    """Pick the rooms shown as IM conversations: one direct room per person.

    libpurple's IMs are addressed by user, so a second direct room with the same
    person cannot be an IM; it stays a chat. The most recently active room wins.
    """
    best: dict[str, RoomState] = {}
    for state in states:
        if not state.is_direct or state.peer_id is None:
            continue
        current = best.get(state.peer_id)
        key = (last_ts.get(state.room_id, 0), state.room_id)
        if current is None or key > (last_ts.get(current.room_id, 0), current.room_id):
            best[state.peer_id] = state
    return {state.room_id for state in best.values()}


def diff_members(
    old: Sequence[Member], new: Sequence[Member]
) -> tuple[list[Member], list[Member], list[tuple[Member, Member]]]:
    """``(added, removed, renamed)`` between two member lists; renamed pairs are ``(old, new)``."""
    old_by_id = {m.user_id: m for m in old}
    new_by_id = {m.user_id: m for m in new}
    added = [m for uid, m in new_by_id.items() if uid not in old_by_id]
    removed = [m for uid, m in old_by_id.items() if uid not in new_by_id]
    renamed = [(old_by_id[uid], m) for uid, m in new_by_id.items() if uid in old_by_id and old_by_id[uid].label != m.label]
    return added, removed, renamed
