"""Every package's version is a declared number, and the runtime reads that one."""

from __future__ import annotations

import configparser
import tomllib

import crawlutron
from tests._ci_contract import _jobs, job_steps
from tests._walk_primitives import workspace_package_dirs, workspace_project
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._mypy_scope_helpers import _jsonc_load_source

SERVICE_ROOT = REPO_ROOT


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

    for name in ("ci.yml", "release.yml", "packaging.yml", "rehearsal.yml", "weekly.yml"):
        text = (SERVICE_ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
        jobs = _jobs(text)
        versions: set[str] = set()
        for job_name, job in jobs.items():
            if "steps" not in job:
                continue  # a reusable job declares `uses`, not steps
            for step in job_steps(text, job_name):
                with_block = step.get("with")
                if isinstance(with_block, dict) and "python-version" in with_block:
                    versions.add(str(with_block["python-version"]))
        assert versions and versions == {"3.12"}, f"{name}: {versions}"
