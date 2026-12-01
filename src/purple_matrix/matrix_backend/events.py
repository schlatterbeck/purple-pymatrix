"""What the backend tells the libpurple side. Plain data: no nio, no libpurple."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Member:
    user_id: str
    label: str  # name shown in the chat, disambiguated when two members share a display name
    power_level: int


@dataclass(frozen=True)
class RoomState:
    """Snapshot of everything the libpurple side shows about a joined room."""

    room_id: str
    name: str
    topic: str
    alias: str | None
    is_direct: bool
    peer_id: str | None  # the other person of a direct room
    members: tuple[Member, ...]  # joined members known so far (lazy loading: possibly not all)
    joined_count: int  # as reported by the server
    own_label: str
    encrypted: bool


@dataclass(frozen=True)
class Invite:
    """Somebody invited this account to a room (or to a direct conversation)."""

    room_id: str
    inviter_id: str | None
    inviter_label: str  # display name when the invitation carries it, else the Matrix ID
    name: str | None  # room name or alias; ``None`` when the invitation has none
    is_direct: bool


@dataclass(frozen=True)
class RoomGone:
    room_id: str


@dataclass(frozen=True)
class Attachment:
    """A file of a message, downloaded to disk: shown as a link, and inline when it is an image."""

    path: str
    name: str
    is_image: bool


@dataclass(frozen=True)
class Line:
    """One line to show in a room's conversation. ``html`` is libpurple markup."""

    room_id: str
    ts_ms: int
    event_id: str
    kind: str  # "message" | "emote" | "notice" | "system" | "membership"
    sender_id: str | None
    sender_label: str | None
    html: str
    own: bool  # sent by this account (from another device)
    delayed: bool  # catch-up after a reconnect
    undecrypted: bool = False  # a placeholder: the message could not be decrypted (yet)
    late: bool = False  # an earlier placeholder, now readable
    attachment: Attachment | None = None  # the downloaded file, when there is one


@dataclass(frozen=True)
class Typing:
    """Who is typing in a room right now (never includes this account)."""

    room_id: str
    user_ids: tuple[str, ...]


@dataclass(frozen=True)
class VerificationRequested:
    """Another session of this account wants to verify this one: ask the user."""

    tx_id: str
    device_label: str


@dataclass(frozen=True)
class VerificationSas:
    """Both sides have exchanged keys: the user compares the emoji with the other session."""

    tx_id: str
    device_label: str
    emoji: tuple[tuple[str, str], ...]  # (emoji, name)
    decimals: tuple[int, ...]


@dataclass(frozen=True)
class VerificationStatus:
    """Progress worth telling the user about (nothing to answer)."""

    tx_id: str
    text: str


@dataclass(frozen=True)
class VerificationEnded:
    """A verification finished or failed: close its dialogs and tell the user."""

    tx_id: str
    text: str
    success: bool


@dataclass(frozen=True)
class SyncComplete:
    """The first sync of this connection has been delivered."""


Event = (
    RoomState | Invite | RoomGone | Line | Typing | SyncComplete
    | VerificationRequested | VerificationSas | VerificationStatus | VerificationEnded
)
