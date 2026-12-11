"""Degrade a corrupt pytest-split duration store to a named verdict, not a crash.

pytest-split 0.11.0 reads the store at configure and catches only FileNotFoundError;
the root conftest's hook runs first and quarantines anything it could not consume.
"""

from __future__ import annotations

import json
import math
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from tests._walk_primitives import read_file_text

VERDICT = "[pytest-split] degraded: the duration store is unreadable; sharding evenly"


def _is_duration(value: object) -> bool:
    """A measured duration: real, finite and non-negative.

    json accepts NaN, Infinity and 1e999, and true is an int subclass that
    would sort as 1s, so the shape check is the guard, not a formality.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value >= 0


def _is_usable(parsed: object) -> bool:
    """pytest-split reads a mapping, or a legacy list of pairs it converts to one."""
    if isinstance(parsed, Mapping):
        return all(_is_duration(value) for value in parsed.values())
    if isinstance(parsed, Sequence) and not isinstance(parsed, (str, bytes)):
        return all(
            isinstance(pair, Sequence)
            and not isinstance(pair, (str, bytes))
            and len(pair) == 2
            and _is_duration(pair[1])
            for pair in parsed
        )
    return False


def _unreadable(path: Path) -> bool:
    """True when pytest-split could not consume the store, text or shape alike."""
    try:
        raw = read_file_text(path)
    except FileNotFoundError:
        return False
    except UnicodeDecodeError:
        return True
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError:
        return True
    return not _is_usable(parsed)


def _quarantine(path: Path) -> bool:
    """Move it aside atomically; False when a racing shard already moved it."""
    try:
        os.replace(path, path.with_name(path.name + ".unreadable"))
    except FileNotFoundError:
        return False
    return True


def pytest_configure(config: pytest.Config) -> None:
    """Quarantine an unreadable store before pytest-split's own configure read."""
    option = config.option
    if option.durations_path is None or not (option.splits or option.store_durations):
        return
    path = Path(option.durations_path)
    if not _unreadable(path):
        return
    if _quarantine(path):
        print(VERDICT, file=sys.stderr)
