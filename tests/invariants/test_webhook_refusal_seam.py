"""The webhook-refusal counter has one increment seam: the store's own UPDATE (#744).

A second module that writes the column in SQL is a second increment site the
single-seam contract never admitted, so the scan names it instead of counting twice.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import canonical_tree, scanned_files
from tests.chokepoint_paths import REPO_ROOT

SEAM = "packages/core/src/crawlutron/storage/watch_store.py"
COLUMN = "webhook_refusals"
WRITE_VERBS = ("UPDATE", "INSERT")


def _in_a_test_home(path: pathlib.Path) -> bool:
    """True when ``path`` lives under a declared test home."""
    resolved = path.resolve()
    return "tests" in resolved.parts


def _increments(path: pathlib.Path) -> list[str]:
    """Every SQL string in ``path`` that both writes and names the column."""
    found: list[str] = []
    for node in ast.walk(canonical_tree(path)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            if COLUMN in text and any(verb in text.upper() for verb in WRITE_VERBS):
                found.append(text)
    return found


def test_only_the_store_increments_the_refusal_column() -> None:
    """One increment site: a second module writing the column reds here, named by path."""
    offenders: list[str] = []
    for path in scanned_files():
        if _in_a_test_home(path) or path.resolve().relative_to(REPO_ROOT).as_posix() == SEAM:
            continue
        offenders.extend(f"{path}: {text!r}" for text in _increments(path))
    assert not offenders, f"the column has a second increment site: {offenders}"


def test_the_seam_itself_is_scanned() -> None:
    """The seam must carry its UPDATE, so the scan cannot pass by guarding a tree
    that already lost the only writer it exists to protect.
    """
    spelling = _increments(REPO_ROOT / SEAM)
    assert len(spelling) == 1, f"the store's own UPDATE spelling is {spelling!r}"
