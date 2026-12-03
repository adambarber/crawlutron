"""Writer for the legacy on-disk cookie jar format.

The product has no plaintext export door, so a test that needs that file writes
it here: a fixture, not a supported surface.
"""

from __future__ import annotations

import json
from pathlib import Path


def write_legacy_jar(path: str | Path, slots: dict[str, dict[str, str]]) -> None:
    """Write ``slots`` as the legacy jar JSON at ``path``."""
    Path(path).write_text(json.dumps(slots), encoding="utf-8")
