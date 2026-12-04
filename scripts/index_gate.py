"""Refuse a gate run whose git index enumerates nothing: every floor would judge an empty set."""

from __future__ import annotations

import sys
from pathlib import Path

from scripts.git_files import run_git


def entry_count(root: Path | None = None) -> int | None:
    """Paths the git index lists, or None when git cannot answer at all."""
    listed = run_git("ls-files", "-z", root=root)
    if listed is None:
        return None
    return sum(1 for name in listed.decode(errors="replace").split("\0") if name)


def main() -> int:
    entries = entry_count()
    if entries is None:
        print(
            "index gate: cannot read the git index, so no gate can judge this tree; refusing the run",
            file=sys.stderr,
        )
        return 1
    if entries == 0:
        print(
            "index gate: the git index is EMPTY (git ls-files lists no path). Every hook carries a "
            "[#1876] files: trigger, so pre-commit would skip all of them and report success; "
            "restore the index (git read-tree HEAD) before committing",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
