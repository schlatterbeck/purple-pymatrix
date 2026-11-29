"""Errors raised by the backend. The libpurple side maps ``ErrorKind`` to
connection error reasons; nothing here depends on libpurple or PyGObject."""
import enum


class ErrorKind(enum.Enum):
    NETWORK = "network"  # temporary: libpurple reconnects with backoff
    INVALID_USERNAME = "invalid-username"
    AUTHENTICATION_FAILED = "authentication-failed"
    AUTHENTICATION_IMPOSSIBLE = "authentication-impossible"
    ENCRYPTION = "encryption"  # TLS problems
    INVALID_SETTINGS = "invalid-settings"
    OTHER = "other"


class MatrixError(Exception):
    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
