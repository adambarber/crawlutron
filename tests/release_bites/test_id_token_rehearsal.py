"""Bite: id-token rehearsal — exact summary and GITHUB_OUTPUT payloads."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from scripts.release.emit_roster import TAG_TREE_MISMATCH
from tests.chokepoint_paths import REPO_ROOT

ABSENT_TAG = "v0.0.0-no-package-carries-this"


def test_absent_tag_rev_parse_failure_is_refused(tmp_path: Path):
    """A tag that fails rev-parse must refuse, not skip the guard (fail closed)."""
    github_output = tmp_path / "github_output"
    result = subprocess.run(
        [sys.executable, "-m", "scripts.release.emit_roster"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env={
            **os.environ,
            "RELEASE_TAG": ABSENT_TAG,
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_OUTPUT": str(github_output),
        },
        check=False,
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert TAG_TREE_MISMATCH in result.stderr
