"""Shared certification check for the ticket architecture review suites."""

from __future__ import annotations

from pathlib import Path


def assert_certified(verdict, tmp_path: Path, review: str) -> None:
    completed = verdict(tmp_path, review)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout
