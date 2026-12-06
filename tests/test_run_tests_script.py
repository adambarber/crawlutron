"""The dev runner: scripts/run-tests.sh resolves its suite dir whatever shell starts it."""

from __future__ import annotations

import os
from pathlib import Path

from scripts.executables import BASH, require_executable
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "run-tests.sh"

#: Stands in for pytest so the probe reports the directory and argv it was given.
SHIM = """#!/bin/sh
printf 'CWD=%s\\n' "$PWD"
printf 'ARGS=%s\\n' "$*"
"""


def _bash(*args: str, cwd: Path, env: dict[str, str]) -> tuple[int, str, str]:
    result = run_cmd([require_executable(BASH), str(SCRIPT), *args], cwd=cwd, env=env)
    return result.returncode, result.stdout, result.stderr


def test_the_runner_resolves_the_repository_root_from_a_foreign_cwd(tmp_path: Path) -> None:
    """The suite dir is the script's own parent, never the caller's directory."""
    shim = tmp_path / "python"
    shim.write_text(SHIM, encoding="utf-8")
    os.chmod(shim, 0o700)
    env = {**os.environ, "CRAWLUTRON_PYTHON": str(shim)}

    code, out, err = _bash("-k", "cookie_namespace", cwd=tmp_path, env=env)

    assert code == 0, err
    assert f"CWD={os.path.realpath(REPO_ROOT)}" in out, out
    assert "ARGS=-m pytest -k cookie_namespace" in out, out


def test_the_runner_executes_pytest_from_the_pinned_venv(tmp_path: Path) -> None:
    """With no override the runner finds the repository venv from a foreign cwd."""
    env = {key: value for key, value in os.environ.items() if key != "CRAWLUTRON_PYTHON"}

    code, out, err = _bash("--version", cwd=tmp_path, env=env)

    assert code == 0, err
    assert out.startswith("pytest "), out
