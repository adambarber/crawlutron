"""Shared harness for the shell gate-script tests: hermetic env, script runner."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.executables import BASH, require_executable
from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd


def gate_env(**overrides: str) -> dict[str, str]:
    """No inherited git plumbing, no GATE_* ambient override, no suite names; the rest inherits."""
    environment = {
        name: value for name, value in git_env(**overrides).items() if not name.startswith("GATE_")
    }
    environment.setdefault("HOME", str(Path.home()))
    # Harness names, not gate overrides: the GATE_ prefix test cannot derive these.
    for name in ("REPO", "OPENCODE_DB", "LANE_TARGET", "OPENCODE_STATE_DIR"):
        environment.pop(name, None)
    environment.update(overrides)
    return environment


def run_gate(script: Path, *, cwd: Path, **overrides: str) -> subprocess.CompletedProcess[str]:
    """Run one gate script from ``cwd`` and return its completed process."""
    return run_cmd([require_executable(BASH), str(script)], cwd=cwd, env=gate_env(**overrides))
