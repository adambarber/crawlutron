"""The sanctioned read door for configuration files loaded at runtime."""

from __future__ import annotations

import pathlib


def read_bytes(path: pathlib.Path) -> bytes:
    """Read one configuration file's bytes through the admitted open door."""
    with path.open("rb") as handle:
        return handle.read()
