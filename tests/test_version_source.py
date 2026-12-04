"""Every package's version is a declared number, and the runtime reads that one."""

from __future__ import annotations

import configparser
import tomllib
from pathlib import Path

import crawlutron
from tests._ci_contract import _jobs, workflow_files
from tests._walk_primitives import read_file_text, workspace_package_dirs, workspace_project
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._mypy_scope_helpers import _jsonc_load_source

SERVICE_ROOT = REPO_ROOT

# The action that installs an interpreter: a workflow using it must say which one.
SETUP_PYTHON = "actions/setup-python"


def _declared_python_versions(steps: list[object]) -> set[str]:
    """The ``python-version`` values one job's steps declare."""
    versions: set[str] = set()
    for step in steps:
        block = step.get("with") if isinstance(step, dict) else None
        if isinstance(block, dict) and "python-version" in block:
            versions.add(str(block["python-version"]))
    return versions


def _python_pins(path: Path) -> dict[str, set[str]]:
    """Every job in one workflow that pins an interpreter, and what it pins.

    Read from the file itself, so a workflow nobody hand-listed is still covered.
    """
    pins: dict[str, set[str]] = {}
    for name, job in _jobs(read_file_text(path)).items():
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue  # a reusable job declares `uses`, not steps
        versions = _declared_python_versions(steps)
        if versions:
            pins[name] = versions
    return pins


def test_every_package_declares_a_static_version() -> None:
    """release-please can only bump a number that exists in the manifest."""
    for path, directory in workspace_package_dirs(SERVICE_ROOT).items():
        project = workspace_project(directory)
        dynamic = project.get("dynamic", [])
        assert isinstance(dynamic, list)
        assert "version" not in dynamic, f"{path} still derives its version at build time"
        assert isinstance(project.get("version"), str), f"{path} declares no version"


def test_the_running_version_is_the_core_declaration() -> None:
    """One home for the number: the pyproject release-please rewrites."""
    assert crawlutron.__version__ == workspace_project(SERVICE_ROOT / "packages/core")["version"]


def test_runtime_has_no_version_literal() -> None:
    """The runtime reads installed metadata; it never supplies a number."""
    source = (SERVICE_ROOT / "packages/core/src/crawlutron/__init__.py").read_text(encoding="utf-8")
    assert "0.0.0" not in source
    assert '_distribution_version("crawlutron-core")' in source


def test_every_python_floor_pin_is_312() -> None:
    """One interpreter family: every checker, workflow and floor agree."""
    assert workspace_project(SERVICE_ROOT)["requires-python"] == ">=3.12"
    table = tomllib.loads((SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ruff = table["tool"]["ruff"]
    assert isinstance(ruff, dict) and ruff.get("target-version") == "py312", ruff
    for path, directory in workspace_package_dirs(SERVICE_ROOT).items():
        assert workspace_project(directory)["requires-python"] == ">=3.12", path

    mypy = configparser.ConfigParser()
    mypy.read(SERVICE_ROOT / "mypy.ini", encoding="utf-8")
    assert mypy["mypy"]["python_version"] == "3.12"
    pyright = _jsonc_load_source((SERVICE_ROOT / "pyrightconfig.json").read_text(encoding="utf-8"))
    assert pyright["pythonVersion"] == "3.12"
    assert (SERVICE_ROOT / ".python-version").read_text(encoding="utf-8").strip().startswith("3.12")
    lock = tomllib.loads((SERVICE_ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert lock["requires-python"] == ">=3.12"

    for workflow in workflow_files(SERVICE_ROOT / ".github" / "workflows"):
        pins = _python_pins(workflow)
        wrong = {job: sorted(versions) for job, versions in pins.items() if versions != {"3.12"}}
        assert not wrong, f"{workflow.name} pins an interpreter other than 3.12: {wrong}"
        if SETUP_PYTHON in read_file_text(workflow):
            assert pins, f"{workflow.name} installs Python and pins no python-version anywhere"
