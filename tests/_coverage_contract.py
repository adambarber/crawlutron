"""Independent oracle and readers for every coverage-source consumer."""

from __future__ import annotations

import re
import shlex
import sys
import tomllib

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
_HELPER_IN_ACTION = re.compile(r'cov_args="\$\((?P<command>[^)]*)\)"')
_LITERAL_COV = re.compile(r"--cov=[^\s\"']+")
_DOCUMENTED_COVERAGE = re.compile(r"^#\s+(python -m coverage run .*)$", re.MULTILINE)


def documented_coverage_command() -> str:
    """The exact documented `python -m coverage run` command line from pyproject."""
    matches = _DOCUMENTED_COVERAGE.findall(read_file_text(PYPROJECT))
    assert len(matches) == 1, f"expected one documented coverage run command, got {matches}"
    return matches[0].strip()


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


def action_helper_invocation() -> tuple[str, ...]:
    """The tokens of the command substitution that fills the door's COV_ARGS."""
    matches = _HELPER_IN_ACTION.findall(action_run_step())
    helper_matches = [match for match in matches if HELPER_MODULE in match]
    assert len(helper_matches) == 1, f"door must invoke {HELPER_MODULE} once to build COV_ARGS: {matches}"
    return tuple(shlex.split(helper_matches[0]))


def action_literal_cov_flags() -> list[str]:
    """Any hand-copied --cov source flags left in the door step."""
    return _LITERAL_COV.findall(action_run_step())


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
    return tuple(re.findall(r"--cov=[^\s]+", makefile_pytest_line()))


def literal_cov_flags(text: str) -> list[str]:
    """Hand-copied --cov source flags present in one consumer's text."""
    return _LITERAL_COV.findall(text)
