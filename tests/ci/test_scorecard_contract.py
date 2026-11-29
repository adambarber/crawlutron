"""Contracts for the Scorecard workflow that the typed workflow rules do not cover."""

from __future__ import annotations

from tests.chokepoint_paths import REPO_ROOT

CODEOWNERS_PATH = REPO_ROOT / ".github" / "CODEOWNERS"


def test_scorecard_codeowners_entry_exists() -> None:
    """scorecard.yml must have a CODEOWNERS owner."""
    content = CODEOWNERS_PATH.read_text(encoding="utf-8")
    assert ".github/workflows/scorecard.yml" in content, "scorecard.yml missing from CODEOWNERS"
    line = next(ln for ln in content.splitlines() if ".github/workflows/scorecard.yml" in ln)
    assert "@adambarber" in line, "scorecard.yml must have @adambarber owner"
