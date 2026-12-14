"""The git process door: one subprocess site for every derived file list.

The caller passes its tree as ``root``, so this module owns no repository root: it
stays a leaf the path door composes. Every git environment is hermetic.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

#: Budget for one git invocation; a hang is a defect, not a reason to wait forever.
TIMEOUT_SECONDS = 30


def _usable_index(root: Path, value: str) -> str | None:
    """The inherited index file when it names a readable index; a broken path is dropped.

    ``git`` hands its hooks a real index path, while a stash helper may point at a path
    that cannot be opened; honoring the latter would judge a tree nobody is committing.
    """
    candidate = Path(value) if os.path.isabs(value) else root / value
    return value if candidate.is_file() else None


def run_git(*args: str, root: Path, keep_index: bool = False, input: bytes | None = None) -> bytes | None:
    """Run one git command in ``root``; None when git cannot answer.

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
            cwd=root,
            env=environment,
            capture_output=True,
            input=input,
            check=True,
            timeout=TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout
