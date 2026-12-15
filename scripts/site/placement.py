"""Classify every tracked markdown document: one ledger row each, or the gate names it unclassified.

The ledger is the gate's only input, so a document that appears without a row is a red that
names the path, and a row that outlives its document is a red that names the vanished path.
"""

from __future__ import annotations

import pathlib
import sys
import tomllib
from collections.abc import Mapping

from scripts.walk_primitives import discovered_files, read_file_text
from utils.paths import REPO_ROOT
from utils.site_model import LedgerRefusal

LEDGER = "docs/retirement-ledger.toml"
BUILD_ROOT = "docs/site/"
DOCUMENT_GLOB = "*.md"
STATUSES = frozenset({"published", "internal"})
UNCLASSIFIED = "unclassified"
EMPTY_LEDGER = "the ledger declares no rows"
MALFORMED_ROW = "a ledger row is not a table with a path"
DRIFT_VERDICT = "the ledger names a document the tree does not hold"
DUPLICATE_ROW = "the ledger declares one document twice"
UNKNOWN_STATUS = "a ledger row declares a status the ledger does not know"
UNKNOWN_FIELD = "a ledger row declares an unknown key"
DRIFTED_VERDICT_HINT = (
    f"`{UNCLASSIFIED}` means the document has no row; add one to `{LEDGER}` with "
    "status 'published' or 'internal'."
)


def tracked_documents(root: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Every git-tracked markdown document, by repo-relative path, minus the build output root."""
    found = (path.relative_to(root).as_posix() for path in discovered_files(root, DOCUMENT_GLOB))
    return tuple(sorted(name for name in found if not name.startswith(BUILD_ROOT)))


def rows(root: pathlib.Path = REPO_ROOT) -> tuple[dict[str, str], ...]:
    """Every validated ledger row, in file order."""
    raw = tomllib.loads(read_file_text(root / LEDGER))
    declared = raw.get("document")
    if not isinstance(declared, list) or not declared:
        raise LedgerRefusal(EMPTY_LEDGER, f"{LEDGER}: add a [[document]] row for each tracked markdown file")
    resolved: list[dict[str, str]] = []
    for index, item in enumerate(declared, start=1):
        where = f"{LEDGER} row {index}"
        if not isinstance(item, Mapping):
            raise LedgerRefusal(MALFORMED_ROW, f"{where}: a row must be a table")
        unknown = sorted(set(item) - {"path", "status"})
        if unknown:
            raise LedgerRefusal(UNKNOWN_FIELD, f"{where}: remove unknown key(s) {unknown}")
        path = item.get("path")
        status = item.get("status")
        if not isinstance(path, str) or not path.strip():
            raise LedgerRefusal(MALFORMED_ROW, f"{where}: path must be a non-empty string")
        if status not in STATUSES:
            raise LedgerRefusal(UNKNOWN_STATUS, f"{where}: {path} must use one of {sorted(STATUSES)}")
        resolved.append({"path": path, "status": str(status)})
    return tuple(resolved)


def placement_offenders(root: pathlib.Path = REPO_ROOT) -> list[str]:
    """Every unclassified document, every row without a document, and every contradiction."""
    tracked = set(tracked_documents(root))
    declared = rows(root)
    offenders: list[str] = []
    seen: set[str] = set()
    for row in declared:
        path = row["path"]
        if path in seen:
            offenders.append(f"{path}: {DUPLICATE_ROW}")
        seen.add(path)
        if path not in tracked:
            offenders.append(f"{path}: {DRIFT_VERDICT}")
    offenders.extend(f"{path}: {UNCLASSIFIED} — {DRIFTED_VERDICT_HINT}" for path in sorted(tracked - seen))
    return offenders


def main(argv: list[str]) -> int:
    """Report every placement offender; the gate writes nothing, so there is no repair verb."""
    del argv
    try:
        offenders = placement_offenders()
    except LedgerRefusal as refusal:
        print(f"{LEDGER}: {refusal}")
        return 2
    if offenders:
        print("\n".join(offenders))
        return 1
    print(f"every tracked markdown document has one {LEDGER} row")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
