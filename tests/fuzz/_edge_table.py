"""The checked-in edge table: inputs a random draw almost never reaches."""

from __future__ import annotations

import json

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files

__all__ = ["edges"]

_TABLE_NAME = "tests/fuzz/corpus/boundary_edges.json"


def _table() -> dict[str, list[str]]:
    """The decoded edge table, read through the sanctioned discovery door."""
    text = discovered_files(REPO_ROOT, _TABLE_NAME, include_content=True).get(REPO_ROOT / _TABLE_NAME)
    if text is None:
        raise TypeError(f"{_TABLE_NAME} is not a tracked file")
    decoded: object = json.loads(text)
    if not isinstance(decoded, dict):
        raise TypeError(f"{_TABLE_NAME} must hold an object of boundary -> inputs")
    return {str(name): [str(item) for item in values] for name, values in decoded.items()}


def edges(boundary: str) -> list[str]:
    """The declared edge inputs for one boundary, decoded from the checked-in table."""
    table = _table()
    if boundary not in table:
        raise TypeError(f"{_TABLE_NAME} declares no list of inputs for boundary {boundary!r}")
    return table[boundary]
