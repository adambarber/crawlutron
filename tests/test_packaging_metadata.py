"""Workspace packaging metadata: the license fields and every internal version pin (#26, #1948)."""

from __future__ import annotations

import pathlib
import tomllib

from tests._walk_primitives import member_src_roots, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_ROOT_MANIFEST = REPO_ROOT / "pyproject.toml"


def _project_field(field: str):
    return tomllib.loads(read_file_text(_ROOT_MANIFEST))["project"][field]


def _read_manifest(path: pathlib.Path) -> tuple[str, str, tuple[str, ...]]:
    """A workspace manifest's name, version and dependency specs, checked as read."""
    project = tomllib.loads(read_file_text(path))["project"]
    name, version = project["name"], project["version"]
    dependencies = project.get("dependencies") or ()
    assert isinstance(name, str) and isinstance(version, str)
    assert isinstance(dependencies, tuple | list)
    return name, version, tuple(str(dependency) for dependency in dependencies)


def _manifests(base: pathlib.Path = REPO_ROOT) -> tuple[tuple[pathlib.Path, str, str, tuple[str, ...]], ...]:
    """Every workspace manifest, root included and members derived from the members glob (#1948)."""
    paths = [base / "pyproject.toml", *(src.parent / "pyproject.toml" for src in member_src_roots(base))]
    return tuple((path, *_read_manifest(path)) for path in paths)


def test_license_is_an_spdx_expression_not_a_table() -> None:
    """The legacy ``{ text = ... }`` table emits a License: field; PEP 639 wants
    a License-Expression, which hatchling writes only for the string form."""
    license_field = _project_field("license")
    assert license_field == "MIT", f"expected an SPDX string, got {license_field!r}"


def test_no_license_classifier_accompanies_the_expression() -> None:
    """Metadata 2.4 makes License-Expression and license classifiers mutually
    exclusive; hatchling rejects a build carrying both."""
    classifiers = _project_field("classifiers")
    offenders = [c for c in classifiers if c.startswith("License ::")]
    assert offenders == []


def _internal_pin_skew(base: pathlib.Path = REPO_ROOT) -> dict[str, tuple[str, str]]:
    """Every internal pin whose floor is not the pinned member's declared version.

    A pin names another workspace member when its requirement name is a member
    name; every manifest is read, not only the root (a member pin rotted before).
    """
    manifests = _manifests(base)
    versions = {name: version for _, name, version, _ in manifests}
    assert versions, "no workspace members discovered; the pin check would green vacuously"
    skew: dict[str, tuple[str, str]] = {}
    for path, _, _, dependencies in manifests:
        for dependency in dependencies:
            name, _, floor = dependency.partition(">=")
            if name in versions and floor != versions[name]:
                label = f"{path.relative_to(base).as_posix()}:{name}"
                skew[label] = (floor, versions[name])
    return skew


def test_every_internal_pin_agrees_with_the_member_version() -> None:
    """A root or member dependency pin is the member's version, never a stale dev0 floor."""
    skew = _internal_pin_skew()
    assert skew == {}, f"internal pins disagree with member versions: {skew}"


def _write_workspace(base: pathlib.Path, pins: tuple[str, ...]) -> None:
    pinned = ", ".join(f'"{pin}"' for pin in pins)
    (base / "pyproject.toml").write_text(
        '[project]\nname = "sample"\nversion = "1.0.0"\n'
        f"dependencies = [{pinned}]\n"
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n',
        encoding="utf-8",
    )
    for name, version in (("core", "1.2.3"), ("extract", "0.5.0")):
        member = base / "packages" / name / "src"
        member.mkdir(parents=True)
        (member.parent / "pyproject.toml").write_text(
            f'[project]\nname = "sample-{name}"\nversion = "{version}"\ndependencies = []\n',
            encoding="utf-8",
        )


def test_an_internal_pin_skew_is_detected_in_a_member_manifest(tmp_path) -> None:
    """The detector bites on a member manifest, which the root-only check never read (#1948)."""
    _write_workspace(tmp_path, ("sample-extract>=0.5.0",))
    member = tmp_path / "packages" / "core" / "pyproject.toml"
    member.write_text(
        '[project]\nname = "sample-core"\nversion = "1.2.3"\ndependencies = ["sample-extract>=0.4.0.dev0"]\n',
        encoding="utf-8",
    )
    assert _internal_pin_skew(tmp_path) == {
        "packages/core/pyproject.toml:sample-extract": ("0.4.0.dev0", "0.5.0")
    }
