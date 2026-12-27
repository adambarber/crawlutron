"""Render every machine-derived document before the gates run.

The documents are pure functions of the tree, including embedded-table owners declared
beside head-banner docs; the roster is their own declarations, so a new generator cannot be forgotten.
"""

from __future__ import annotations

import importlib
import sys

from scripts.git_files import run_git
from scripts.site.declarations import declared_documents
from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT


def _render_all() -> list[str]:
    """Rewrite each declared document that differs; return the ones that had drifted."""
    drifted: list[str] = []
    for relative, module in sorted(declared_documents().items()):
        path = REPO_ROOT / relative
        before = read_file_text(path) if path.exists() else ""
        status = importlib.import_module(module).main(["--render"])
        if status != 0:
            raise RuntimeError(f"{module} --render exited {status} for {relative}")
        if read_file_text(path) != before:
            drifted.append(relative)
    return drifted


def _stage(drifted: list[str]) -> None:
    """Stage the repairs: pre-commit refuses an unstaged one, so the tree must carry it."""
    if run_git("add", "--", *drifted) is None:
        raise RuntimeError("git add failed: the regenerated documents stay unstaged")


def main(argv: list[str]) -> int:
    """Render, then stage each document that had drifted."""
    del argv
    try:
        drifted = _render_all()
    except (OSError, RuntimeError) as exc:
        print(f"generated documents could not be re-rendered: {exc}")
        return 1
    if not drifted:
        print("generated documents match the tree")
        return 0
    try:
        _stage(drifted)
    except (OSError, RuntimeError) as exc:
        print(f"generated documents regenerated but not staged: {exc}")
        return 1
    print("generated documents regenerated and staged: " + ", ".join(drifted))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
