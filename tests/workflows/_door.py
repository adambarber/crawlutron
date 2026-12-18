"""The run-tests door's effective argv, executed from its own script, and its marker selection."""

from __future__ import annotations

import shlex
import shutil
import sys
from pathlib import Path
from subprocess import CompletedProcess
from typing import TypedDict, Unpack

from scripts.executables import BASH, require_executable
from scripts.walk_primitives import read_file_text
from tests._coverage_contract import derived_flags
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.workflows._model import parse_document

ACTION_PATH = REPO_ROOT / ".github/actions/run-tests/action.yml"
PROBE_NAME = "test_marker_probe.py"


class _DoorCallKwargs(TypedDict, total=False):
    """Optional keyword arguments for the door's Run pytest step."""

    marker: str
    shard: str
    splits: str
    collect_out: str
    dist: str
    browser: bool
    helper_stdout: str | None


_PROBE = """import pytest


@pytest.mark.browser
def test_browser_row() -> None:
    pass


@pytest.mark.slow
def test_slow_row() -> None:
    pass


def test_plain_row() -> None:
    pass
"""


def marker_default() -> str:
    """The marker the action applies when its caller passes none."""
    document, _ = parse_document(ACTION_PATH)
    assert isinstance(document, dict)
    inputs = document["inputs"]
    assert isinstance(inputs, dict)
    marker = inputs["marker"]
    assert isinstance(marker, dict)
    return str(marker["default"])


def _run_door(
    tmp_path: Path,
    *,
    marker: str = "not (browser or slow or real_pbkdf2)",
    shard: str = "",
    splits: str = "",
    collect_out: str = "",
    dist: str = "",
    browser: bool = False,
    helper_stdout: str | None = None,
) -> CompletedProcess[str]:
    """Run the door's Run pytest step against stub binaries and return the process."""
    document, _ = parse_document(ACTION_PATH)
    assert isinstance(document, dict)
    steps = document["runs"]["steps"]
    step = next(step for step in steps if isinstance(step, dict) and step.get("name") == "Run pytest")
    log = tmp_path / "calls.log"
    log.unlink(missing_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    log_line = f'printf "ARG:%s\\n" "$@" >> "{log}"\nprintf "END\\n" >> "{log}"\n'
    flags = " ".join(derived_flags()) if helper_stdout is None else helper_stdout
    helper = (
        f'if [ "$1" = "-m" ] && [ "$2" = "scripts.coverage_source_pkgs" ] && [ "$3" = "--cov-args" ]; then\n'
        f"  printf '%s\\n' {shlex.quote(flags)}\n  exit 0\nfi\n"
    )
    python.write_text(f"#!/bin/sh\n{helper}{log_line}", encoding="utf-8")
    python.chmod(0o755)
    xvfb = bin_dir / "xvfb-run"
    xvfb.write_text('#!/bin/bash\nshift\nexec "$@"\n', encoding="utf-8")
    xvfb.chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/bin:/usr/bin",
        "GITHUB_OUTPUT": str(output),
        "MARKER": marker,
        "BROWSER": "true" if browser else "false",
        "SHARD": shard,
        "SPLITS": splits,
        "COLLECT_OUT": collect_out,
        "DIST": dist,
    }
    script = str(step["run"]).replace("${{ github.job }}", "battery")
    return run_cmd([require_executable(BASH), "-e", "-c", script], cwd=tmp_path, env=env)


def door_process(tmp_path: Path, *, helper_stdout: str | None = None) -> CompletedProcess[str]:
    """Run the door's Run pytest step against stub binaries and return the process."""
    return _run_door(tmp_path, helper_stdout=helper_stdout)


def door_calls(tmp_path: Path, **kwargs: Unpack[_DoorCallKwargs]) -> list[list[str]]:
    """Every pytest invocation the door's Run pytest step makes, from a stub that logs its argv."""
    completed = _run_door(tmp_path, **kwargs)
    assert completed.returncode == 0, completed.stderr
    log = tmp_path / "calls.log"
    calls: list[list[str]] = []
    current: list[str] = []
    for line in read_file_text(log).splitlines() if log.exists() else []:
        if line == "END":
            calls.append(current)
            current = []
        else:
            current.append(line.removeprefix("ARG:"))
    return calls


def call_kinds(calls: list[list[str]]) -> list[str]:
    """Each door invocation labelled by what it does: collect the inventory, or run."""
    return ["collect" if "--collect-only" in call else "run" for call in calls]


def door_argv(
    tmp_path: Path,
    *,
    marker: str,
    shard: str = "",
    splits: str = "",
    browser: bool = False,
    helper_stdout: str | None = None,
) -> list[str]:
    """The argv of the door's final (run) invocation, via stub binaries."""
    calls = door_calls(
        tmp_path,
        marker=marker,
        shard=shard,
        splits=splits,
        browser=browser,
        helper_stdout=helper_stdout,
    )
    assert calls
    return calls[-1]


def marker_of(argv: list[str]) -> str:
    """The marker an argv hands pytest: the value after the LAST -m (argv opens with `-m pytest`)."""
    last = len(argv) - 1 - argv[::-1].index("-m")
    return argv[last + 1]


def effective_marker(tmp_path: Path, raw_marker: str) -> str:
    """The marker the door hands pytest after its own normalization."""
    return marker_of(door_argv(tmp_path, marker=raw_marker))


def selected_rows(root: Path, *, marker: str | None = None) -> set[str]:
    """The probe rows a marker selects under the live pytest.ini, run by real pytest."""
    shutil.copyfile(REPO_ROOT / "pytest.ini", root / "pytest.ini")
    (root / PROBE_NAME).write_text(_PROBE, encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "--co", "-q", "-n0"]
    if marker is not None:
        command += ["-m", marker]
    command.append(PROBE_NAME)
    completed = run_cmd(command, cwd=root)
    assert completed.returncode == 0, completed.stderr
    return {line.rsplit("::", 1)[-1] for line in completed.stdout.splitlines() if "::" in line}
