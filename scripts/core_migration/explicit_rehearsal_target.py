"""Refuse implicit transport selection in opt-in rehearsal clients."""

from __future__ import annotations

import configparser
from pathlib import Path


def require_explicit_rehearsal_transport(option_file: Path) -> None:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        loaded = parser.read(option_file, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeError):
        raise ValueError("could not read client option file") from None
    if not loaded or not parser.has_section("client"):
        raise ValueError("client option file requires an explicit host or socket")
    client = parser["client"]
    if not (client.get("host", "").strip() or client.get("socket", "").strip()):
        raise ValueError("client option file requires an explicit host or socket")
