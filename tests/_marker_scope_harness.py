"""Shared subprocess collection harness for directory marker scope contracts."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import member_src_roots
from tests.chokepoint_paths import REPO_ROOT


def assert_workspace_import() -> None:
    """Prove crawlutron imports from this workspace checkout."""
    import crawlutron

    module_path = Path(str(crawlutron.__file__)).resolve()
    assert module_path.is_relative_to(REPO_ROOT), module_path


def workspace_env() -> dict[str, str]:
    """Build the subprocess environment for collecting against this workspace."""
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    roots = [str(path) for path in member_src_roots(REPO_ROOT)]
    env["PYTHONPATH"] = os.pathsep.join([*roots, str(REPO_ROOT)])
    return env


def run_pytest(cwd: Path, *args: str) -> tuple[int, str]:
    """Run collect-only pytest and return its status and combined output."""
    command = [
        sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-o",
        "addopts=",
        "-p",
        "no:cacheprovider",
        *args,
    ]
    completed = run_cmd(command, cwd=cwd, env=workspace_env())
    return completed.returncode, completed.stdout + completed.stderr


def collect_nodes(cwd: Path, *args: str) -> tuple[int, list[str], str]:
    """Run collect-only pytest and return status, test node ids and output."""
    returncode, output = run_pytest(cwd, *args)
    nodes = [line for line in output.splitlines() if "::" in line and line.startswith("tests/")]
    return returncode, nodes, output
