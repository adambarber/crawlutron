"""Independent oracle and readers for every coverage-source consumer."""

from __future__ import annotations

import os
import shlex
import sys
import tomllib
from pathlib import Path

from scripts.executables import require_executable
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import own_code_roots, yoyo_migration_dirs

ACTION = REPO_ROOT / ".github" / "actions" / "run-tests" / "action.yml"
MAKEFILE = REPO_ROOT / "Makefile"
PYPROJECT = REPO_ROOT / "pyproject.toml"
HELPER_MODULE = "scripts.coverage_source_pkgs"
HELPER_FLAG = "--cov-args"
_DOCUMENTED_COMMAND_PREFIX = "python -m coverage run "
_COV_FLAG_PREFIX = "--cov="
_COV_ARGS_MARKER = 'cov_args="$('
_COV_ARGS_CLOSE = ')"'


def documented_coverage_command() -> str:
    """The exact documented `python -m coverage run` command line from pyproject."""
    matches: list[str] = []
    for raw in read_file_text(PYPROJECT).splitlines():
        if not raw.startswith("#") or len(raw) < 2 or not raw[1].isspace():
            continue
        body = raw[1:].lstrip()
        if body.startswith(_DOCUMENTED_COMMAND_PREFIX):
            matches.append(body.rstrip())
    assert len(matches) == 1, f"expected one documented coverage run command, got {matches}"
    return matches[0]


def derived_sources() -> tuple[str, ...]:
    """Independent expectation: pyproject source_pkgs, migration dirs and own-code roots."""
    raw = tomllib.loads(read_file_text(PYPROJECT))
    declared = raw["tool"]["coverage"]["run"]["source_pkgs"]
    migrations = tuple(path.relative_to(REPO_ROOT).as_posix() for path in yoyo_migration_dirs())
    return tuple(str(item) for item in declared) + migrations + own_code_roots()


def derived_flags() -> tuple[str, ...]:
    """The --cov flags derived from the independent source list."""
    return tuple(f"--cov={source}" for source in derived_sources())


def run_helper() -> tuple[str, ...]:
    """Run the derivation helper exactly as every consumer invokes it."""
    proc = run_cmd([sys.executable, "-m", HELPER_MODULE, HELPER_FLAG], cwd=REPO_ROOT, check=True)
    return tuple(proc.stdout.split())


def action_run_step() -> str:
    """The Run pytest step script from the run-tests door."""
    import yaml

    document = yaml.safe_load(read_file_text(ACTION))
    steps = document["runs"]["steps"]
    step = next(item for item in steps if isinstance(item, dict) and item.get("name") == "Run pytest")
    return str(step["run"])


def action_exec_lines() -> tuple[str, ...]:
    """The two browser and non-browser pytest exec lines in the door."""
    lines = tuple(
        line for line in action_run_step().splitlines() if "pytest" in line and "--cov-report=" in line
    )
    assert len(lines) == 2, f"expected browser and non-browser pytest exec lines, got {lines}"
    return lines


def _cov_args_commands(run: str) -> list[str]:
    """Every `cov_args="$(...)"` command substitution body in a shell script."""
    found: list[str] = []
    cursor = 0
    while True:
        start = run.find(_COV_ARGS_MARKER, cursor)
        if start < 0:
            return found
        body_start = start + len(_COV_ARGS_MARKER)
        end = run.find(_COV_ARGS_CLOSE, body_start)
        if end < 0:
            return found
        found.append(run[body_start:end])
        cursor = end + len(_COV_ARGS_CLOSE)


def action_helper_invocation() -> tuple[str, ...]:
    """The tokens of the command substitution that fills the door's COV_ARGS."""
    commands = _cov_args_commands(action_run_step())
    helper_commands = [command for command in commands if HELPER_MODULE in command]
    assert len(helper_commands) == 1, f"door must invoke {HELPER_MODULE} once to build COV_ARGS: {commands}"
    return tuple(shlex.split(helper_commands[0]))


def action_literal_cov_flags() -> list[str]:
    """Any hand-copied --cov source flags left in the door step."""
    return literal_cov_flags(action_run_step())


def action_coverage_flags() -> tuple[str, ...]:
    """Flags the door computes after proving both exec lines splice COV_ARGS."""
    tokens = action_helper_invocation()
    assert tokens[1:] == ("-m", HELPER_MODULE, HELPER_FLAG), f"unexpected door helper invocation: {tokens}"
    run = action_run_step()
    assert 'read -r -a COV_ARGS <<< "$cov_args"' in run, "door must parse helper output into COV_ARGS"
    assert '"${COV_ARGS[@]}"' in run, "door must splice the COV_ARGS array"
    for line in action_exec_lines():
        assert '"${COV_ARGS[@]}"' in line, f"door exec line does not splice COV_ARGS: {line}"
    return run_helper()


def makefile_pytest_line() -> str:
    """The expanded coverage-report pytest recipe line from make -n."""
    proc = run_cmd([require_executable("make"), "-n", "coverage-report"], cwd=REPO_ROOT, check=True)
    lines = [line for line in proc.stdout.splitlines() if "pytest" in line]
    assert len(lines) == 1, f"expected one coverage-report pytest line, got {lines}"
    return lines[0]


def makefile_coverage_flags() -> tuple[str, ...]:
    """The --cov flags the Makefile coverage-report recipe actually expands to."""
    return tuple(literal_cov_flags(makefile_pytest_line()))


def _logical_lines(text: str) -> list[str]:
    """Shell logical lines with trailing backslash continuations joined."""
    logical: list[str] = []
    buffer = ""
    for line in text.splitlines():
        buffer += line
        trailing = len(buffer) - len(buffer.rstrip("\\"))
        if trailing % 2 == 1:
            buffer = buffer[:-1] + " "
            continue
        logical.append(buffer)
        buffer = ""
    if buffer:
        logical.append(buffer)
    return logical


def literal_cov_flags(text: str) -> list[str]:
    """Hand-copied --cov source flags present in one consumer's shell lines."""
    flags: list[str] = []
    for line in _logical_lines(text):
        for token in shlex.split(line, comments=True):
            if token.startswith(_COV_FLAG_PREFIX) and len(token) > len(_COV_FLAG_PREFIX):
                flags.append(token)
    return flags


def run_coverage_probe(root: Path, body: str, *, data_file: Path) -> None:
    """Measure one real coverage probe script under root at data_file."""
    probe = root / "_coverage_probe.py"
    probe.write_text(body, encoding="utf-8")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(root)
    proc = run_cmd(
        [sys.executable, "-m", "coverage", "run", "--data-file", str(data_file), str(probe)],
        cwd=root,
        env=environment,
    )
    assert proc.returncode == 0, proc.stderr
    assert data_file.is_file()
