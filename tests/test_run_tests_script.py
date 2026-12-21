"""The dev runner resolves its suite dir from the script's own path, whatever the caller's cwd."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from scripts.executables import BASH, require_executable
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "run-tests.sh"


def _shim(path: Path, label: str) -> Path:
    """Stand in for pytest, reporting which interpreter ran and from where."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'#!/bin/sh\nprintf "LABEL={label}\\n"\nprintf "CWD=%s\\n" "$PWD"\nprintf "ARGS=%s\\n" "$*"\n',
        encoding="utf-8",
    )
    os.chmod(path, 0o700)
    return path


def _run(script: Path, *args: str, cwd: Path, env: dict[str, str]) -> tuple[int, str, str]:
    result = run_cmd([require_executable(BASH), str(script), *args], cwd=cwd, env=env)
    return result.returncode, result.stdout, result.stderr


def _fabricated_tree(tmp_path: Path) -> tuple[Path, Path]:
    """Copy the runner into its own tree so the layout, not this checkout, decides."""
    tree = tmp_path / "tree"
    script = tree / "scripts" / "run-tests.sh"
    script.parent.mkdir(parents=True)
    shutil.copyfile(SCRIPT, script)
    return tree, script


def _override_env(tmp_path: Path) -> dict[str, str]:
    override = _shim(tmp_path / "override" / "python", "OVERRIDE")
    return {**os.environ, "CRAWLUTRON_PYTHON": str(override)}


def test_the_runner_resolves_the_repository_root_from_a_foreign_cwd(tmp_path: Path) -> None:
    """The suite dir is the script's own parent, never the caller's directory."""
    env = _override_env(tmp_path)

    code, out, err = _run(SCRIPT, "-k", "cookie_namespace", cwd=tmp_path, env=env)

    assert code == 0, err
    assert "LABEL=OVERRIDE" in out, out
    assert f"CWD={os.path.realpath(REPO_ROOT)}" in out, out
    assert "ARGS=-m pytest -k cookie_namespace" in out, out


def _run_tree_venv(tmp_path: Path, *args: str) -> tuple[Path, int, str, str]:
    """Run the fabricated tree's runner with no override and a PATH-only fallback."""
    tree, script = _fabricated_tree(tmp_path)
    _shim(tree / ".venv" / "bin" / "python", "TREE-VENV")
    env = {**os.environ, "PATH": str(tmp_path / "path-bin")}
    env.pop("CRAWLUTRON_PYTHON", None)
    code, out, err = _run(script, *args, cwd=tmp_path, env=env)
    return tree, code, out, err


def test_the_runner_prefers_the_tree_venv_over_path_python3(tmp_path: Path) -> None:
    """No override: an existing .venv/bin/python wins over whatever PATH resolves."""
    _shim(tmp_path / "path-bin" / "python3", "PATH-PYTHON3")
    tree, code, out, err = _run_tree_venv(tmp_path, "--version")

    assert code == 0, err
    assert "LABEL=TREE-VENV" in out, out
    assert f"CWD={os.path.realpath(tree)}" in out, out
    assert "LABEL=PATH-PYTHON3" not in out, out


def test_the_runner_override_wins_over_the_tree_venv(tmp_path: Path) -> None:
    """An explicit CRAWLUTRON_PYTHON beats the suite tree's own venv."""
    tree, script = _fabricated_tree(tmp_path)
    _shim(tree / ".venv" / "bin" / "python", "TREE-VENV")
    env = _override_env(tmp_path)

    code, out, err = _run(script, "--version", cwd=tmp_path, env=env)

    assert code == 0, err
    assert "LABEL=OVERRIDE" in out, out
    assert "LABEL=TREE-VENV" not in out, out


def test_the_runner_accepts_no_arguments_under_nounset(tmp_path: Path) -> None:
    """Kills M-RUNNER-EMPTY-AT: bash 3.2 nounset expands empty ${@} as unbound."""
    _tree, code, out, err = _run_tree_venv(tmp_path)

    assert code == 0, err
    assert "LABEL=TREE-VENV" in out, out
    assert "ARGS=-m pytest" in out, out
