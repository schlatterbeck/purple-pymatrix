"""Dialogs for the verification of this session (main thread only)."""
from typing import Callable

import gi

gi.require_version("Pgi", "1.0")
from gi.repository import GLib, Pgi

from . import log
from .matrix_backend.events import (
    VerificationEnded,
    VerificationRequested,
    VerificationSas,
    VerificationStatus,
)

TITLE = "Matrix session verification"
EVENTS = (VerificationRequested, VerificationSas, VerificationStatus, VerificationEnded)


class VerificationUI:
    """Shows what the backend wants the user to see and reports the answers.

    ``on_answer(tx_id, what)`` is called with ``what`` one of ``"accept"``, ``"decline"``,
    ``"match"``, ``"mismatch"``.
    """

    def __init__(self, connection: Pgi.Connection, on_answer: Callable[[str, str], None]) -> None:
        self._conn = connection
        self._on_answer = on_answer

    def handle(self, event) -> None:
        try:
            if isinstance(event, VerificationRequested):
                self._ask(
                    event.tx_id, "Verify this session?",
                    "%s, another session of your account, wants to verify this session. "
                    "Continue only if you started this yourself." % event.device_label,
                    "Verify", "Ignore", ("accept", "decline"),
                )
            elif isinstance(event, VerificationSas):
                emoji = "   ".join("%s %s" % pair for pair in event.emoji)
                numbers = " ".join("%04d" % n for n in event.decimals)
                self._ask(
                    event.tx_id, "Do these emoji match the ones shown by %s?" % event.device_label,
                    "%s\n\nIf your system cannot show emoji, compare these numbers instead: %s" % (emoji, numbers),
                    "They match", "They don't match", ("match", "mismatch"),
                )
            elif isinstance(event, VerificationStatus):
                self._conn.notify_info(TITLE, event.text, None)
            elif isinstance(event, VerificationEnded):
                self._conn.close_requests()
                if event.success:
                    self._conn.notify_info(TITLE, "Session verified", event.text)
                else:
                    self._conn.notify_error(TITLE, "Verification failed", event.text)
        except GLib.Error as exc:
            log.warning("could not show a verification dialog: %s" % exc.message)

    def _ask(self, tx_id: str, primary: str, secondary: str, first: str, second: str, answers) -> None:
        # Only one dialog at a time: a newer step replaces an older one.
        self._conn.close_requests()
        self._conn.request_choice(TITLE, primary, secondary, first, second, self._answered, (tx_id, answers))

    def _answered(self, choice: int, data) -> None:
        tx_id, answers = data
        self._on_answer(tx_id, answers[choice])
