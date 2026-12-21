"""Authoritative marker owner for the generative fuzz suites under this directory."""

from __future__ import annotations

from pathlib import Path

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark only collected tests under tests/fuzz with the fuzz marker."""
    fuzz_root = Path(__file__).resolve().parent
    for item in items:
        if fuzz_root in Path(item.path).resolve().parents:
            item.add_marker(pytest.mark.fuzz)
