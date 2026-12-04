"""No member may declare a readme/license-files path whose file is absent.

Hatchling fails a wheel build on a missing path and no gate builds one, so every uv
member is checked; an empty manifest dies in conftest, so that guard is monkeypatch-only.
"""

from __future__ import annotations

import pathlib
import sys
import tomllib

import pytest

from tests._walk_primitives import workspace_package_dirs

#: Fields whose value names repo-relative paths hatch requires to exist.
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


def _declared_paths(value: object) -> list[str]:
    """The repo-relative paths one field names: a string, a list, or a table's ``file``."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        named = value.get("file")
        return [named] if isinstance(named, str) else []
    if isinstance(value, list):
        return [name for name in value if isinstance(name, str)]
    return []


def _missing_path_fields(pyproject: dict[str, object], package_dir: pathlib.Path) -> list[str]:
    missing: list[str] = []
    project = pyproject.get("project")
    if not isinstance(project, dict):
        return missing
    for field in _PATH_FIELDS:
        for name in _declared_paths(project.get(field)):
            if not (package_dir / name).exists():
                missing.append(f"{field} {name}")
    return missing


def _planted_derivation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, members: dict[str, dict[str, str]]
) -> None:
    """Plant ``member -> {relative file: text}`` under ``tmp_path`` and point the gate there."""
    roots: dict[str, pathlib.Path] = {}
    for name, files in members.items():
        directory = tmp_path / name
        directory.mkdir(parents=True, exist_ok=True)
        for relative, text in files.items():
            (directory / relative).write_text(text, encoding="utf-8")
        roots[name] = directory
    monkeypatch.setattr(sys.modules[__name__], "workspace_package_dirs", lambda: {".": tmp_path, **roots})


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
    _planted_derivation(
        tmp_path, monkeypatch, {"apps/planted": {"pyproject.toml": '[project]\nreadme = "README.md"\n'}}
    )
    with pytest.raises(AssertionError, match="apps/planted: readme README.md"):
        test_every_member_pyproject_path_field_resolves()


def test_a_missing_license_file_entry_names_that_entry(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One absent entry in a list reds naming the entry, not just the member."""
    _planted_derivation(
        tmp_path,
        monkeypatch,
        {
            "packages/planted": {
                "pyproject.toml": '[project]\nlicense-files = ["LICENSE", "NOTICE"]\n',
                "LICENSE": "MIT\n",
            }
        },
    )
    with pytest.raises(AssertionError, match="license-files NOTICE"):
        test_every_member_pyproject_path_field_resolves()


def test_a_table_form_readme_naming_a_missing_file_reds(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PEP 621 allows ``readme = {file = ...}``; a missing file there reds too."""
    _planted_derivation(
        tmp_path,
        monkeypatch,
        {
            "packages/table": {
                "pyproject.toml": (
                    '[project]\nreadme = {file = "README.md", content-type = "text/markdown"}\n'
                )
            }
        },
    )
    with pytest.raises(AssertionError, match="packages/table: readme README.md"):
        test_every_member_pyproject_path_field_resolves()


def test_a_table_form_readme_whose_file_exists_is_quiet(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A table-form readme whose file is present is not an offender."""
    _planted_derivation(
        tmp_path,
        monkeypatch,
        {
            "packages/table": {
                "pyproject.toml": (
                    '[project]\nreadme = {file = "README.md", content-type = "text/markdown"}\n'
                ),
                "README.md": "# planted\n",
            }
        },
    )
    test_every_member_pyproject_path_field_resolves()


def test_a_member_declaring_no_path_fields_is_quiet(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member declaring neither field is not an offender."""
    _planted_derivation(
        tmp_path, monkeypatch, {"packages/planted": {"pyproject.toml": '[project]\nname = "planted"\n'}}
    )
    test_every_member_pyproject_path_field_resolves()


def test_an_empty_member_derivation_reds_loudly(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zero derived members is a gate defect, never 'all paths present'."""
    monkeypatch.setattr(sys.modules[__name__], "workspace_package_dirs", lambda: {".": tmp_path})
    with pytest.raises(AssertionError, match="declares no workspace members"):
        test_every_member_pyproject_path_field_resolves()
