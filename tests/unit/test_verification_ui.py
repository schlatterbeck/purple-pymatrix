"""verification_ui.py: backend verification events -> libpurple dialogs and answers."""
from gi.repository import GLib, Pgi

from purple_matrix.matrix_backend.events import (
    VerificationEnded,
    VerificationRequested,
    VerificationSas,
    VerificationStatus,
)
from purple_matrix.verification_ui import TITLE, VerificationUI

from fakes import FakeConnection


def make():
    connection = FakeConnection()
    answers = []
    ui = VerificationUI(connection, lambda tx_id, what: answers.append((tx_id, what)))
    return connection, answers, ui


def request(connection):
    (args,) = connection.called("request_choice")
    return args


def test_request_asks_to_accept_or_ignore():
    connection, answers, ui = make()
    ui.handle(VerificationRequested("tx", "Phone"))
    assert connection.called("close_requests") == [()]
    title, primary, secondary, first, second, callback, data = request(connection)
    assert (title, primary, first, second) == (TITLE, "Verify this session?", "Verify", "Ignore")
    assert "Phone" in secondary
    callback(0, data)
    callback(1, data)
    assert answers == [("tx", "accept"), ("tx", "decline")]


def test_sas_shows_emoji_and_numbers():
    connection, answers, ui = make()
    ui.handle(VerificationSas("tx", "Phone", (("😀", "grinning"), ("🎉", "party")), (12, 3456)))
    title, primary, secondary, first, second, callback, data = request(connection)
    assert primary == "Do these emoji match the ones shown by Phone?"
    assert "😀 grinning   🎉 party" in secondary
    assert "0012 3456" in secondary
    assert (first, second) == ("They match", "They don't match")
    callback(0, data)
    callback(1, data)
    assert answers == [("tx", "match"), ("tx", "mismatch")]


def test_status_is_an_information_line():
    connection, answers, ui = make()
    ui.handle(VerificationStatus("tx", "Waiting for the other session"))
    assert connection.called("notify_info") == [(TITLE, "Waiting for the other session", None)]


def test_ended_closes_dialogs_and_reports_success():
    connection, answers, ui = make()
    ui.handle(VerificationEnded("tx", "detail", True))
    assert connection.called("close_requests") == [()]
    assert connection.called("notify_info") == [(TITLE, "Session verified", "detail")]


def test_ended_reports_a_failure():
    connection, answers, ui = make()
    ui.handle(VerificationEnded("tx", "detail", False))
    assert connection.called("notify_error") == [(TITLE, "Verification failed", "detail")]


def test_glib_errors_are_logged_not_raised():
    connection, answers, ui = make()
    connection.fail_on["notify_info"] = GLib.Error("the dialog is gone")
    ui.handle(VerificationStatus("tx", "text"))
    assert any(call[1] == Pgi.DebugLevel.WARNING for call in Pgi.calls)
