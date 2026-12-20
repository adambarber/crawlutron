"""Shared recorder for fake ``gh`` command runners."""

from __future__ import annotations

from collections.abc import Sequence


def record_argv(calls: list[list[str]], argv: Sequence[str]) -> None:
    """Append one copied argv to the recorded call log."""
    calls.append(list(argv))


__all__ = ["record_argv"]
