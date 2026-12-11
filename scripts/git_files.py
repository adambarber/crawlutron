"""One git invocation door for every derived file list and script.

The single `subprocess.run` git site: scripts and the walk door pass their tree as
`root`. A hermetic environment keeps a caller's `GIT_DIR` out of the answer.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from utils.paths import REPO_ROOT

TIMEOUT_SECONDS = 30


def _usable_index(root: Path | None, value: str) -> str | None:
    """The inherited index file when it names a readable index; a broken path is dropped.

    ``git`` hands its hooks a real index path, while a stash helper may point at a path
    that cannot be opened; honoring the latter would judge a tree nobody is committing.
    """
    base = REPO_ROOT if root is None else root
    candidate = Path(value) if os.path.isabs(value) else base / value
    return value if candidate.is_file() else None


def run_git(
    *args: str, root: Path | None = None, keep_index: bool = False, input: bytes | None = None
) -> bytes | None:
    """Run one git command in ``root`` (default: the repository); None when git cannot answer.

    ``keep_index`` preserves a usable ``GIT_INDEX_FILE`` so a caller sees the tree being
    committed; ``input`` feeds stdin-reading commands such as ``interpret-trailers``.
    """
    git = shutil.which("git")
    if git is None:
        return None
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    if keep_index and "GIT_INDEX_FILE" in os.environ:
        inherited = _usable_index(root, os.environ["GIT_INDEX_FILE"])
        if inherited is not None:
            environment["GIT_INDEX_FILE"] = inherited
    try:
        completed = subprocess.run(
            [git, *args],
            cwd=REPO_ROOT if root is None else root,
            env=environment,
            capture_output=True,
            input=input,
            check=True,
            timeout=TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout


def tracked_paths(root: Path | None = None) -> list[str]:
    """Every tracked path relative to ``root`` (default: the repository), or an empty list."""
    output = run_git("ls-files", "-z", root=root)
    if output is None:
        return []
    return [name for name in output.decode().split("\0") if name]
