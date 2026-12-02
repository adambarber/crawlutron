"""A suppression naming a file the tree no longer holds must red, not linger.

An exemption table entry for a deleted module is not merely stale: if a file
reappears at that path it is silently re-armed as exempt.
"""

from __future__ import annotations

import pathlib

from tests.chokepoint_paths import REPO_ROOT
from tests.invariants import _layer_skips


def _tables() -> dict[str, tuple[str, ...]]:
    """Every skip/admission table in the layer gate, by name."""
    tables: dict[str, tuple[str, ...]] = {}
    for name, value in vars(_layer_skips).items():
        if not name.startswith(("SKIP_", "ALLOWED_")):
            continue
        if isinstance(value, (tuple, frozenset)) and all(isinstance(entry, str) for entry in value):
            tables[name] = tuple(sorted(value))
    return tables


def _missing(entries: tuple[str, ...], root: pathlib.Path) -> list[str]:
    """Entries naming a path that does not exist under ``root``."""
    return [entry for entry in entries if not (root / entry.rstrip("/")).exists()]


def test_layer_exemptions_name_real_files() -> None:
    """Every row in the layer tables points at a file (or directory) that exists."""
    offenders = [
        f"{name}: {entry}" for name, entries in _tables().items() for entry in _missing(entries, REPO_ROOT)
    ]
    assert not offenders, "exemption tables name paths that no longer exist:\n" + "\n".join(offenders)


def test_the_tables_are_read_not_empty() -> None:
    """The gate would pass vacuously if the tables vanished; name what it reads."""
    tables = _tables()
    assert {
        "SKIP_SETTINGS",
        "SKIP_EXECUTOR",
        "SKIP_MUTABLE",
        "SKIP_EGRESS",
        "ALLOWED_SETTINGS",
    } <= tables.keys()


def test_a_phantom_row_is_flagged(tmp_path: pathlib.Path) -> None:
    """The bite: an exempt path with no file behind it is reported by name."""
    (tmp_path / "real.py").write_text("")
    entries = ("real.py", "gone.py")
    assert _missing(entries, tmp_path) == ["gone.py"]
