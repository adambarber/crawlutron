"""Typed pin grammar records shared by the offline check and upstream resolver."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class UsesRef:
    """One parsed ``uses:`` line: the ref token and its optional comment token."""

    ref: str
    comment: str | None
