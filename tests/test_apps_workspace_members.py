"""The uv workspace declares the apps/* members (Stage 1: declare and govern).

Zero code moves: the apps are declaration-only stubs, and these red on main.
"""

from __future__ import annotations

import pathlib

from tests._walk_primitives import (
    discovered_files,
    import_roots,
    package_roots,
    uv_workspace_members,
    workspace_package_dirs,
    workspace_project,
)
from tests.chokepoint_paths import REPO_ROOT

_APPS = ("apps/service", "apps/cli", "apps/mcp")


def test_the_workspace_manifest_declares_the_apps_split() -> None:
    """The members glob covers apps/* and expands to the three app members."""
    members = uv_workspace_members()
    assert members is not None, "pyproject.toml declares no [tool.uv.workspace].members"
    assert "apps/*" in members, f"workspace members must declare the apps glob, got {members}"
    expanded = set(workspace_package_dirs()) - {"."}
    for app in _APPS:
        assert app in expanded, f"the members glob must expand to {app!r}, got {sorted(expanded)}"


def test_every_app_member_is_a_declaration_only_stub() -> None:
    """Stage 1 declares identity without code: name, version, and no python."""
    for app in _APPS:
        directory = REPO_ROOT / app
        assert (directory / "pyproject.toml").is_file(), f"{app}/pyproject.toml is missing"
        project = workspace_project(directory)
        leaf = app.split("/")[-1]
        assert project.get("name") == f"crawlutron-{leaf}-app", f"{app} must be named crawlutron-{leaf}-app"
        assert isinstance(project.get("version"), str), f"{app} declares no version"
        assert not _holds_python(directory), f"{app} holds python; Stage 1 declares only"


def test_every_workspace_member_is_classified_by_the_packaging_derivation() -> None:
    """A member without an import name is a declared stub, never a silent skip:
    the import-name gates see only import_roots, so python without wheel
    packages would escape all of them."""
    for path, directory in workspace_package_dirs().items():
        if path == ".":
            continue  # the root is the workspace container, not a member root
        shipped = [root for root in import_roots() if root.startswith(f"{path}/")]
        if _holds_python(directory):
            assert path in package_roots(), f"python-bearing member {path!r} is not a derived package root"
            assert shipped, (
                f"member {path!r} holds python but ships no import root; "
                "the import-name gates would skip it silently"
            )
        else:
            assert path not in package_roots(), f"codeless member {path!r} leaked into package roots"
            assert not shipped, f"codeless member {path!r} ships import roots {shipped}"


def _holds_python(directory: pathlib.Path) -> bool:
    return bool(discovered_files(directory, "*.py"))


def test_every_app_stub_declares_a_readme_that_exists() -> None:
    """Each declared app member needs a README: hatchling emits no long_description
    without one and `twine check --strict` refuses the wheel."""
    apps = [d for path, d in workspace_package_dirs().items() if path.startswith("apps/")]
    assert apps, "no app members declared in the workspace"
    for directory in apps:
        readme = workspace_project(directory).get("readme")
        assert readme, f"{directory} declares no readme; twine check --strict fails its wheel"
        assert (directory / str(readme)).is_file(), (
            f"{directory} declares readme {readme!r} but the file is missing"
        )
