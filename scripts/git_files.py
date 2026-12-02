"""One git invocation door for the derived file lists every script reads.

Two scripts used to hold their own `subprocess.run` git site; this is the single
site they share. A hermetic environment keeps a caller's `GIT_DIR` out of the answer.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from utils.paths import REPO_ROOT

TIMEOUT_SECONDS = 30


def run_git(*args: str, root: Path | None = None) -> bytes | None:
    """Run one git command in ``root`` (default: the repository); None when git cannot answer."""
    git = shutil.which("git")
    if git is None:
        return None
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    try:
        completed = subprocess.run(
            [git, *args],
            cwd=REPO_ROOT if root is None else root,
            env=environment,
            capture_output=True,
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
