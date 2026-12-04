"""No packaged member may declare a readme/license-files path whose file is absent.

Hatchling fails a wheel build when a declared path is missing, and no gate builds
a wheel; every uv workspace member's pyproject is checked here instead.
"""

from __future__ import annotations

import pathlib
import sys
import tomllib

import pytest

from tests._walk_primitives import workspace_package_dirs

#: Fields whose value is a repo-relative path (or list of paths) hatch requires to exist.
_PATH_FIELDS = ("readme", "license-files")


def _member_pyprojects() -> tuple[tuple[str, pathlib.Path, dict[str, object]], ...]:
    """``(name, pyproject, table)`` for every uv workspace member, from the manifest.

    The member set is the ``members`` glob, never a literal root tuple; the ``.``
    entry is the workspace root project, which is not a member.
    """
    members = {name: directory for name, directory in workspace_package_dirs().items() if name != "."}
    if not members:
        raise AssertionError("the uv manifest declares no workspace members: this gate would check nothing")
    found: list[tuple[str, pathlib.Path, dict[str, object]]] = []
    for name, directory in sorted(members.items()):
        pyproject = directory / "pyproject.toml"
        found.append((name, pyproject, tomllib.loads(pyproject.read_text(encoding="utf-8"))))
    return tuple(found)


def _missing_path_fields(pyproject: dict[str, object], package_dir: pathlib.Path) -> list[str]:
    missing: list[str] = []
    project = pyproject.get("project")
    if not isinstance(project, dict):
        return missing
    for field in _PATH_FIELDS:
        value = project.get(field)
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            continue
        for name in value:
            if not isinstance(name, str) or not (package_dir / name).exists():
                missing.append(field)
    return missing


def _planted_derivation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, bodies: dict[str, str]
) -> None:
    """Plant each ``member -> pyproject`` under ``tmp_path`` and point the gate there."""
    members: dict[str, pathlib.Path] = {}
    for name, body in bodies.items():
        directory = tmp_path / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "pyproject.toml").write_text(body, encoding="utf-8")
        members[name] = directory
    monkeypatch.setattr(sys.modules[__name__], "workspace_package_dirs", lambda: {".": tmp_path, **members})


def test_every_member_pyproject_path_field_resolves() -> None:
    """Declared paths must exist; undeclared extras are deliberately not checked."""
    offenders: list[str] = []
    for name, path, pyproject in _member_pyprojects():
        for field in _missing_path_fields(pyproject, path.parent):
            offenders.append(f"{name}: {field} names a file not present under {name}/")
    assert not offenders, "\n".join(offenders)


def test_a_missing_readme_in_any_member_root_reds(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An app member's missing readme reds, naming it: the hole the packages glob left."""
    _planted_derivation(tmp_path, monkeypatch, {"apps/planted": '[project]\nreadme = "README.md"\n'})
    with pytest.raises(AssertionError, match="apps/planted: readme"):
        test_every_member_pyproject_path_field_resolves()


def test_a_missing_license_file_entry_reds(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A license-files entry naming an absent file reds for that member."""
    _planted_derivation(
        tmp_path, monkeypatch, {"packages/planted": '[project]\nlicense-files = ["LICENSE"]\n'}
    )
    with pytest.raises(AssertionError, match="packages/planted: license-files"):
        test_every_member_pyproject_path_field_resolves()


def test_a_member_declaring_no_path_fields_is_quiet(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member declaring neither field is not an offender."""
    _planted_derivation(tmp_path, monkeypatch, {"packages/planted": '[project]\nname = "planted"\n'})
    test_every_member_pyproject_path_field_resolves()


def test_an_empty_member_derivation_reds_loudly(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zero derived members is a gate defect, never 'all paths present'."""
    monkeypatch.setattr(sys.modules[__name__], "workspace_package_dirs", lambda: {".": tmp_path})
    with pytest.raises(AssertionError, match="declares no workspace members"):
        test_every_member_pyproject_path_field_resolves()
