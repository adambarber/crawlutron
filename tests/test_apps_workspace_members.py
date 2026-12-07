"""The uv workspace declares the apps/* members and classifies each one honestly."""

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
from tests.chokepoint_paths import APP_ROOTS, REPO_ROOT

#: Every app member the workspace declares, derived from the members glob so a
#: fourth app lands in this suite instead of silently joining nothing.
_APPS = tuple(path for path in workspace_package_dirs() if path.startswith("apps/"))

#: Each app member and the import root its wheel ships; ``None`` is a declared
#: stub that ships no python until its own wave fills it.
_APP_IMPORT_ROOT: dict[str, str | None] = {
    "apps/cli": "crawlutron_cli",
    "apps/service": "crawlutron_service",
    "apps/mcp": "crawlutron_mcp_app",
}


def test_the_workspace_manifest_declares_the_apps_split() -> None:
    """The members glob covers apps/* and expands to the three app members."""
    members = uv_workspace_members()
    assert members is not None, "pyproject.toml declares no [tool.uv.workspace].members"
    assert "apps/*" in members, f"workspace members must declare the apps glob, got {members}"
    expanded = set(workspace_package_dirs()) - {"."}
    assert _APPS, "the members glob expands to no apps/* member"
    for app in _APPS:
        assert app in expanded, f"the members glob must expand to {app!r}, got {sorted(expanded)}"


def test_every_app_member_is_named_and_versioned() -> None:
    """Every app member is a manifest with a static, uniquely named distribution."""
    names: list[str] = []
    for app in _APPS:
        directory = REPO_ROOT / app
        assert (directory / "pyproject.toml").is_file(), f"{app}/pyproject.toml is missing"
        project = workspace_project(directory)
        name = str(project.get("name", ""))
        assert name.startswith("crawlutron-"), f"{app} is named {name!r}, outside the crawlutron family"
        assert isinstance(project.get("version"), str), f"{app} declares no version"
        names.append(name)
    assert len(names) == len(set(names)), f"two app members declare one distribution: {sorted(names)}"


def test_every_app_member_is_classified_by_its_own_manifest() -> None:
    """An app's manifest states which stage it is in: a stub ships no python and no
    wheel packages, a real app ships exactly its declared import root. The two halves
    are checked against the live tree, so an app cannot be in between."""
    for app in _APPS:
        assert app in _APP_IMPORT_ROOT, f"{app} is a workspace app member with no declared import root"
        expected = _APP_IMPORT_ROOT[app]
        directory = REPO_ROOT / app
        holds_python = _holds_python(directory)
        shipped = [root for root in import_roots() if root.startswith(f"{app}/")]
        if expected is None:
            assert not holds_python, f"{app} holds python but is declared a stub"
            assert not shipped, f"stub app {app} ships import roots {shipped}"
        else:
            assert holds_python, f"{app} ships {expected} but holds no python"
            assert shipped == [f"{app}/src/{expected}"], (
                f"{app} must ship exactly {app}/src/{expected}, got {shipped}"
            )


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


def test_a_python_bearing_app_without_a_wheel_package_reds_the_derivation(tmp_path: pathlib.Path) -> None:
    """The classification bites: an app holding python but no wheel ``packages`` list
    derives as a package root shipping no import root, which the member check refuses."""
    (tmp_path / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["apps/*"]\n')
    app = tmp_path / "apps" / "cli"
    (app / "src" / "crawlutron_cli").mkdir(parents=True)
    (app / "src" / "crawlutron_cli" / "__init__.py").write_text("")
    (app / "pyproject.toml").write_text(
        '[project]\nname = "crawlutron-cli-app"\nversion = "0.1.0"\n'
        "[tool.hatch.build.targets.wheel]\nbypass-selection = true\n"
    )
    sibling = tmp_path / "apps" / "svc"
    (sibling / "src" / "crawlutron_svc").mkdir(parents=True)
    (sibling / "src" / "crawlutron_svc" / "__init__.py").write_text("")
    (sibling / "pyproject.toml").write_text(
        '[project]\nname = "crawlutron-svc-app"\nversion = "0.1.0"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/crawlutron_svc"]\n'
    )
    assert package_roots(tmp_path) == ("apps/cli", "apps/svc")
    assert import_roots(tmp_path) == ("apps/svc/src/crawlutron_svc",), (
        "a wheel-less app must ship no import root: the import-name gates would skip it"
    )


def _holds_python(directory: pathlib.Path) -> bool:
    return bool(discovered_files(directory, "*.py"))


def test_a_directory_without_a_manifest_is_not_a_member(tmp_path: pathlib.Path) -> None:
    """uv's own rule: a member dir carries a ``pyproject.toml``. A stray directory
    under the members glob must not enter the packaging surface."""
    (tmp_path / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    real = tmp_path / "packages" / "real"
    real.mkdir(parents=True)
    (real / "pyproject.toml").write_text('[project]\nname = "real"\nversion = "0.1.0"\n')
    (tmp_path / "packages" / "stray").mkdir()
    assert set(workspace_package_dirs(tmp_path)) == {".", "packages/real"}


def test_every_python_bearing_app_is_inside_the_governed_app_surface() -> None:
    """An app's code must sit inside APP_ROOTS: the behaviour gates (egress, dial,
    env, redaction) walk only those roots, so an app outside them is scanned by
    nothing and greens by absence."""
    governed = set(APP_ROOTS)
    ungoverned = [
        root
        for root in import_roots()
        if root.startswith("apps/") and (REPO_ROOT / root).is_dir() and REPO_ROOT / root not in governed
    ]
    assert not ungoverned, f"python-bearing app roots outside APP_ROOTS: {ungoverned}"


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
