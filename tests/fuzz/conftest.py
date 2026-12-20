"""Authoritative marker owner for the generative fuzz suites under this directory."""

from __future__ import annotations

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every collected test in tests/fuzz with the fuzz marker."""
    for item in items:
        item.add_marker(pytest.mark.fuzz)
