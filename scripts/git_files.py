"""One git invocation door for every derived file list and script.

The process call lives in ``utils.git``; this module keeps the repository-root
default every script caller relies on.
"""

from __future__ import annotations

from pathlib import Path

from utils.git import run_git as _run_git
from utils.paths import REPO_ROOT


def run_git(
    *args: str, root: Path | None = None, keep_index: bool = False, input: bytes | None = None
) -> bytes | None:
    """Run one git command in ``root`` (default: this repository)."""
    return _run_git(*args, root=root or REPO_ROOT, keep_index=keep_index, input=input)


def tracked_paths(root: Path | None = None) -> list[str]:
    """Every tracked path relative to ``root`` (default: the repository), or an empty list."""
    output = run_git("ls-files", "-z", root=root)
    if output is None:
        return []
    return [name for name in output.decode().split("\0") if name]
