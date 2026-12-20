"""Shared infrastructure for the commit-msg gate test suites."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import scripts.commit_citation_gate as gate
import scripts.git_files as git_files
from scripts.executables import GIT, require_executable
from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT

__all__ = [
    "GIT",
    "REPO_ROOT",
    "gate",
    "git_env",
    "git_files",
    "require_executable",
    "run_cmd",
]


def run_gate(msg_file: Path, identity: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the production gate script on one message file as a subprocess."""
    return subprocess.run(
        [sys.executable, "-m", "scripts.commit_citation_gate", str(msg_file)],
        cwd=REPO_ROOT,
        env=git_env(**identity),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def git(root: Path, *args: str) -> None:
    """Run one loud setup git command inside a scratch repository."""
    completed = run_cmd([require_executable(GIT), "-C", str(root), *args], env=git_env())
    assert completed.returncode == 0, completed.stderr
