"""Structural marker for the invariant layer (#252).

Every test under tests/invariants/ asserts on app/ source SYNTAX, not runtime
behavior, so the package is the `structural` set and `-m structural` reselects it.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark only collected tests under tests/invariants with the structural marker."""
    invariants_root = Path(__file__).resolve().parent
    for item in items:
        if invariants_root in Path(item.path).resolve().parents:
            item.add_marker(pytest.mark.structural)
