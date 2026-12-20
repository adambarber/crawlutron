"""Shared real-repository helpers for coverage guard tests."""

from __future__ import annotations

from pathlib import Path

from scripts.git_files import run_git


def git_output(root: Path, *args: str) -> bytes:
    """Run one git command in root and return its bytes, failing loud on None."""
    output = run_git(*args, root=root)
    assert output is not None, f"git {' '.join(args)} failed in {root}"
    return output


def write_text(path: Path, text: str) -> None:
    """Write UTF-8 text, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
