"""Residual contract tests for weekly.yml not covered by the typed workflow rules."""

from __future__ import annotations

import shlex
import tempfile
from collections.abc import Iterator
from functools import cache
from pathlib import Path

from tests._manifest_contract import mutmut_dev_pin
from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT
WORKFLOW_PATH = SERVICE_ROOT / ".github" / "workflows" / "weekly.yml"
PYPROJECT_PATH = SERVICE_ROOT / "pyproject.toml"


def workflow_document() -> dict[object, object]:
    """Load and parse the weekly workflow."""
    import yaml

    document = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(document, dict), "weekly.yml is not a workflow"
    return document


def test_weekly_workflow_exists() -> None:
    """weekly.yml must exist."""
    assert WORKFLOW_PATH.exists(), "weekly.yml does not exist"


def test_weekly_import_check_matches_source_pkgs() -> None:
    """weekly.yml lowest-direct probe must import exactly the source_pkgs from pyproject.toml."""
    doc = workflow_document()
    jobs = doc.get("jobs")
    assert isinstance(jobs, dict), "jobs must be a mapping"

    resolution_job = jobs.get("lowest-direct-resolution")
    assert isinstance(resolution_job, dict), "lowest-direct-resolution job required"

    steps = resolution_job.get("steps")
    assert isinstance(steps, list), "lowest-direct-resolution job must have steps"

    import_step = None
    for step in steps:
        if not isinstance(step, dict):
            continue
        run = step.get("run", "")
        if "import" in run and ("crawlutron" in run or "admission" in run or "safe_url" in run):
            import_step = step
            break

    assert import_step is not None, "import verification step required"

    import re

    expected_packages = _get_source_pkgs_from_pyproject()

    run_cmd = import_step.get("run", "")
    match = re.search(r"packages\s*=\s*\[(.*?)\]", run_cmd, re.DOTALL)
    assert match, f"could not find packages list in import step: {run_cmd}"

    packages_str = match.group(1)
    found_packages = re.findall(r"['\"]([^'\"]+)['\"]", packages_str)
    found_packages = [pkg.replace("-", "_") for pkg in found_packages]

    assert set(found_packages) == set(expected_packages), (
        f"workflow import list {sorted(found_packages)} does not match "
        f"pyproject.toml source_pkgs {sorted(expected_packages)}"
    )


def _get_source_pkgs_from_pyproject() -> list[str]:
    """Derive the expected source_pkgs from pyproject.toml."""
    import tomllib

    with PYPROJECT_PATH.open("rb") as f:
        data = tomllib.load(f)
    source_pkgs = data.get("tool", {}).get("coverage", {}).get("run", {}).get("source_pkgs", [])
    assert isinstance(source_pkgs, list), "source_pkgs must be a list"
    return [str(pkg) for pkg in source_pkgs]


def test_mutmut_in_dev_dependencies() -> None:
    """Installed mutmut equals the manifest-derived pin; the venv bridges
    manifest authority to the CLI probe. No skip if stale -- sync, never
    mask.
    """
    import importlib.metadata
    import tomllib

    installed = importlib.metadata.version("mutmut")
    manifest_pin = mutmut_dev_pin()
    assert installed == manifest_pin.split("==", 1)[1], (
        f"installed mutmut {installed} does not match manifest pin {manifest_pin}"
    )

    with PYPROJECT_PATH.open("rb") as f:
        data = tomllib.load(f)

    dev_deps = data.get("project", {}).get("optional-dependencies", {}).get("dev", [])
    assert isinstance(dev_deps, list), "dev dependencies must be a list"

    mutmut_found = any(dep == manifest_pin for dep in dev_deps)
    assert mutmut_found, f"{manifest_pin} not found in dev dependencies: {dev_deps}"


def _mutmut_cli_surface(scratch: Path) -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    """Derive commands and flags from the PINNED mutmut CLI, not ambient install.

    mutmut 3.x loads config at import time and refuses a repo without a [mutmut]
    section: the probe runs in a scratch project so the guard sees the real CLI.
    """
    from tests._subprocess_helpers import run_cmd

    mutmut_bin = SERVICE_ROOT / ".venv" / "bin" / "mutmut"
    scratch_project = scratch / "mutmut-cli-probe"
    scratch_project.mkdir()
    (scratch_project / "setup.cfg").write_text("[mutmut]\nsource_paths=src\n", encoding="utf-8")

    def run_help(*args: str) -> str:
        completed = run_cmd([str(mutmut_bin), *args, "--help"], capture=True, check=True, cwd=scratch_project)
        return completed.stdout

    commands = frozenset(_click_commands(run_help()))
    assert commands, "could not parse any mutmut command from the pinned CLI help"
    assert "run" in commands, "pinned mutmut CLI lost its run command"

    flags: dict[str, frozenset[str]] = {}
    for command in commands:
        flags[command] = frozenset(_click_flags(run_help(str(command)))) | {"--help"}

    return commands, flags


@cache
def _pinned_mutmut_surface() -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    """The pinned CLI's commands and flags, probed once per session.

    The surface is a property of the installed pin, not of any test: without this
    cache, four tests booted the CLI eleven times each to re-derive one dict.
    """
    scratch = Path(tempfile.mkdtemp(prefix="mutmut-cli-probe-"))
    return _mutmut_cli_surface(scratch)


def _click_commands(help_text: str) -> list[str]:
    """Parse command names from click's 'Commands:' section."""
    commands: list[str] = []
    in_commands = False
    for line in help_text.splitlines():
        if line.strip() == "Commands:":
            in_commands = True
            continue
        if in_commands:
            stripped = line.strip()
            if not stripped:
                break
            commands.append(stripped.split()[0])
    return commands


def _click_flags(help_text: str) -> list[str]:
    """Parse flag names from click's 'Options:' section."""
    flags: list[str] = []
    in_options = False
    for line in help_text.splitlines():
        if line.strip() == "Options:":
            in_options = True
            continue
        if in_options:
            stripped = line.strip()
            if not stripped:
                break
            for token in stripped.split():
                if token.startswith("-"):
                    flags.append(token.split("=")[0])
                    break
    return flags


def _mutmut_argument_lists(document: object) -> Iterator[list[str]]:
    """Yield argument vectors for every mutmut call in a workflow document."""
    if not isinstance(document, dict):
        return
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        return
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            run = step.get("run", "")
            if not isinstance(run, str):
                continue
            for line in run.replace("\\\n", " ").splitlines():
                if "mutmut" not in line:
                    continue
                tokens = shlex.split(line, comments=True)
                for position, token in enumerate(tokens):
                    if Path(token).name == "mutmut":
                        yield tokens[position + 1 :]


def _flag_offenders(args: list[str], commands: frozenset[str], flags: dict[str, frozenset[str]]) -> list[str]:
    """Every mutmut argument vector the pinned CLI cannot satisfy, named by refusal."""
    offenders: list[str] = []
    command = next((arg for arg in args if not arg.startswith("-")), None)
    if command not in commands:
        offenders.append(f"unknown mutmut command {command!r}; supported: {sorted(commands)}")
        return offenders
    unsupported = [arg for arg in args if arg.startswith("-") and arg.split("=")[0] not in flags[command]]
    if unsupported:
        offenders.append(f"flags absent from pinned mutmut {command}: {unsupported}")
    return offenders


def _mutmut_flag_offenders(
    document: object, commands: frozenset[str], flags: dict[str, frozenset[str]]
) -> list[str]:
    """Every workflow mutmut call the pinned CLI cannot satisfy, named by refusal."""
    return [
        offender
        for args in _mutmut_argument_lists(document)
        for offender in _flag_offenders(args, commands, flags)
    ]


def test_the_probe_invokes_only_flags_from_the_pinned_mutmut_cli() -> None:
    """The probe's own mutmut argv must stay inside the pinned CLI's run surface."""
    import scripts.mutation_probe as probe

    commands, flags = _pinned_mutmut_surface()
    offenders = _flag_offenders(list(probe.MUTMUT_RUN_ARGS), commands, flags)
    assert not offenders, offenders


def test_the_stats_command_uses_only_the_pinned_mutmut_cli_surface() -> None:
    """The stats export argv is a contract surface too, not only the run argv."""
    import scripts.mutation_probe as probe

    commands, flags = _pinned_mutmut_surface()
    offenders = _flag_offenders(list(probe.MUTMUT_STATS_ARGS), commands, flags)
    assert not offenders, offenders


def test_the_probe_flag_guard_bites_a_reintroduced_two_x_flag() -> None:
    """Bite: a planted 2.x flag in the probe's argv is refused by name against the pin."""
    commands, flags = _pinned_mutmut_surface()
    offenders = _flag_offenders(["run", "--paths-to-mutate", "tests/invariants"], commands, flags)
    assert len(offenders) == 1, offenders
    assert "--paths-to-mutate" in offenders[0], offenders


def test_mutmut_guard_names_a_reintroduced_two_x_flag_and_command(tmp_path: Path) -> None:
    """Bite: planted 2.x flags AND commands are refused by name against the pin."""
    planted_flag = {
        "jobs": {"weekly": {"steps": [{"run": ".venv/bin/mutmut run --paths-to-mutate tests/invariants"}]}}
    }
    commands, flags = _pinned_mutmut_surface()
    assert list(_mutmut_argument_lists(planted_flag)) == [["run", "--paths-to-mutate", "tests/invariants"]]
    assert "run" in commands and "--paths-to-mutate" not in flags["run"]
    offenders = _mutmut_flag_offenders(planted_flag, commands, flags)
    assert len(offenders) == 1, offenders
    assert "--paths-to-mutate" in offenders[0], offenders

    planted_command = {
        "jobs": {"weekly": {"steps": [{"run": ".venv/bin/mutmut junitxml --mutation-path tests/invariants"}]}}
    }
    assert list(_mutmut_argument_lists(planted_command)) == [
        ["junitxml", "--mutation-path", "tests/invariants"]
    ]
    assert "junitxml" not in commands
    offenders = _mutmut_flag_offenders(planted_command, commands, flags)
    assert len(offenders) == 1, offenders
    assert "unknown mutmut command" in offenders[0], offenders
    assert "junitxml" in offenders[0], offenders


def test_weekly_has_no_broken_mutation_job() -> None:
    """The never-working mutmut 2.x job must stay removed until the pin supports it."""
    jobs = workflow_document().get("jobs")
    assert isinstance(jobs, dict)
    assert "mutation-testing" not in jobs
