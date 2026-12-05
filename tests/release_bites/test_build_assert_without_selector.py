"""Bite: build_assert.py refuses a build with no SELECTOR selected.

It proves the refusal message only; the Dockerfile COPY contract is
tests/test_dockerfile_contract.py.
"""

from __future__ import annotations

import os
import subprocess

from tests.chokepoint_paths import REPO_ROOT


def test_an_unselected_build_assert_refusal_is_named():
    """build_assert.py names the missing SELECTOR instead of failing obscurely."""
    repo_root = REPO_ROOT
    venv_python = repo_root / ".venv" / "bin" / "python"
    result = subprocess.run(
        [str(venv_python), "-m", "scripts.release.build_assert"],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "SELECTOR"},
        cwd=str(repo_root),
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0, f"Expected refusal, got: {combined!r}"
    assert "ERROR: SELECTOR environment variable is required" in combined, (
        f"Expected specific refusal, got: {combined!r}"
    )
