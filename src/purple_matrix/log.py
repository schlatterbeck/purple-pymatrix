"""Thin wrapper over libpurple's debug log (visible in Pidgin's debug window)."""
import gi

gi.require_version("Pgi", "1.0")
from gi.repository import Pgi

CATEGORY = "pymatrix"


def misc(message: str) -> None:
    Pgi.debug(Pgi.DebugLevel.MISC, CATEGORY, message)


def info(message: str) -> None:
    Pgi.debug(Pgi.DebugLevel.INFO, CATEGORY, message)


def warning(message: str) -> None:
    Pgi.debug(Pgi.DebugLevel.WARNING, CATEGORY, message)


def error(message: str) -> None:
    Pgi.debug(Pgi.DebugLevel.ERROR, CATEGORY, message)
