"""Workspace packaging metadata: the license fields and every internal version pin (#26, #1948)."""

from __future__ import annotations

import pathlib
import tomllib

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import Specifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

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


def _internal_requirement(dependency: str) -> Requirement | None:
    """The requirement for ``dependency`` when it names a specifier, else ``None``."""
    try:
        return Requirement(dependency)
    except InvalidRequirement:
        return None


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
    """Every internal pin the pinned member's declared version does not satisfy.

    A pin names another workspace member when its requirement name is a member
    name; every manifest is read, not only the root (a member pin rotted before).
    """
    manifests = _manifests(base)
    versions = {canonicalize_name(name): Version(version) for _, name, version, _ in manifests}
    assert versions, "no workspace members discovered; the pin check would green vacuously"
    skew: dict[str, tuple[str, str]] = {}
    for path, _, _, dependencies in manifests:
        for dependency in dependencies:
            requirement = _internal_requirement(dependency)
            if requirement is None:
                continue
            member = canonicalize_name(requirement.name)
            if member not in versions:
                continue
            pinned = versions[member]
            if _pin_names_the_member(requirement.specifier, pinned):
                continue
            label = f"{path.relative_to(base).as_posix()}:{requirement.name}"
            skew[label] = (str(requirement.specifier), str(pinned))
    return skew


_PIN_OPERATORS = frozenset({">=", "=="})  # a comparison that names the member version itself


def _pin_names_the_member(specifier: SpecifierSet, version: Version) -> bool:
    """True only when every comparison names ``version`` and does not exclude it.

    A floor below the member lets a resolver pick an older artifact, and ``<``/``!=``
    is not a lockstep pin; versions parse, so ``>=0.5`` IS ``>=0.5.0``.
    """
    if not specifier:
        return False
    return all(_comparison_names_the_member(comparison, version) for comparison in specifier)


def _comparison_names_the_member(comparison: Specifier, version: Version) -> bool:
    """True when one comparison names exactly ``version``, never a range around it.

    Measured: ``~=0.5`` admits ``0.5.7`` and ``0.9.0`` and ``~=0.5.0`` admits ``0.5.7``,
    so a compatible release is a range like ``<``/``!=``; ``==0.5.*`` names no version.
    """
    if comparison.operator not in _PIN_OPERATORS:
        return False
    try:
        named = Version(comparison.version)
    except InvalidVersion:
        return False
    return named == version


def test_every_internal_pin_agrees_with_the_member_version() -> None:
    """A root or member dependency pin is the member's version, never a stale dev0 floor."""
    skew = _internal_pin_skew()
    assert skew == {}, f"internal pins disagree with member versions: {skew}"


def _write_workspace(base: pathlib.Path, pins: tuple[str, ...]) -> None:
    pinned = ", ".join(f'"{pin}"' for pin in pins)
    base.mkdir(parents=True, exist_ok=True)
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
    _write_workspace(tmp_path, ("sample-extract==0.5.0",))
    member = tmp_path / "packages" / "core" / "pyproject.toml"
    member.write_text(
        '[project]\nname = "sample-core"\nversion = "1.2.3"\ndependencies = ["sample-extract==0.6.0"]\n',
        encoding="utf-8",
    )
    assert _internal_pin_skew(tmp_path) == {
        "packages/core/pyproject.toml:sample-extract": ("==0.6.0", "0.5.0")
    }


def test_a_floor_pin_below_the_member_version_is_a_skew(tmp_path) -> None:
    """A floor is not the lockstep pin: it lets a resolver pick an older member (#1948)."""
    _write_workspace(tmp_path, ("sample-extract>=0.4.0",))
    assert _internal_pin_skew(tmp_path) == {"pyproject.toml:sample-extract": (">=0.4.0", "0.5.0")}


def test_a_floor_above_the_member_version_is_a_skew(tmp_path) -> None:
    """The qualifying direction bites too: a pin the member version cannot meet."""
    _write_workspace(tmp_path, ("sample-extract>=0.6.0",))
    assert _internal_pin_skew(tmp_path) == {"pyproject.toml:sample-extract": (">=0.6.0", "0.5.0")}


def test_a_pin_that_excludes_the_member_version_is_a_skew(tmp_path) -> None:
    """``!=`` and ``<`` name the member's spelling while refusing it (#1948)."""
    for pin in ("sample-extract!=0.5.0", "sample-extract<0.5.0", "sample-extract<=0.5.0"):
        _write_workspace(tmp_path / pin[-8:], (pin,))
        assert _internal_pin_skew(tmp_path / pin[-8:]) == {
            "pyproject.toml:sample-extract": (pin.removeprefix("sample-extract"), "0.5.0")
        }, pin


def test_a_pin_naming_the_member_version_in_another_spelling_is_quiet(tmp_path) -> None:
    """``>=0.5`` IS ``>=0.5.0`` once parsed; the spelling is not the version (#1948)."""
    _write_workspace(tmp_path, ("sample-extract>=0.5",))
    assert _internal_pin_skew(tmp_path) == {}


def test_exact_pins_are_quiet_while_compatible_ranges_are_reported(tmp_path) -> None:
    """A specifier-only pin is always read: ``==`` names the version, ``~=`` names a range."""
    _write_workspace(tmp_path / "exact", ("sample-extract==0.5.0",))
    assert _internal_pin_skew(tmp_path / "exact") == {}
    for label, pin in (("compatible", "sample-extract~=0.5.0"), ("wide", "sample-extract~=0.6.0")):
        _write_workspace(tmp_path / label, (pin,))
        assert _internal_pin_skew(tmp_path / label) == {
            "pyproject.toml:sample-extract": (pin.removeprefix("sample-extract"), "0.5.0")
        }, pin


def test_a_compatible_release_admits_a_later_patch_so_it_is_a_skew(tmp_path) -> None:
    """Measured: ``~=0.5.0`` names ``0.5.0`` yet resolves ``0.5.7``: a range, not a pin."""
    _write_workspace(tmp_path, ("sample-extract~=0.5.0",))
    assert _internal_pin_skew(tmp_path) == {"pyproject.toml:sample-extract": ("~=0.5.0", "0.5.0")}


def test_a_short_compatible_release_admits_two_minor_lines_so_it_is_a_skew(tmp_path) -> None:
    """Measured: ``~=0.5`` admits both ``0.5.7`` and ``0.9.0``: two ranges deep."""
    _write_workspace(tmp_path, ("sample-extract~=0.5",))
    assert _internal_pin_skew(tmp_path) == {"pyproject.toml:sample-extract": ("~=0.5", "0.5.0")}


def test_a_wildcard_pin_is_a_skew_rather_than_a_crash(tmp_path) -> None:
    """``==0.5.*`` names no version, and unparsed it would raise instead of verdict (#1948)."""
    _write_workspace(tmp_path, ("sample-extract==0.5.*",))
    assert _internal_pin_skew(tmp_path) == {"pyproject.toml:sample-extract": ("==0.5.*", "0.5.0")}


def test_a_pin_naming_an_extra_is_matched_to_its_member(tmp_path) -> None:
    """``pkg[extra]>=x`` names the member ``pkg``: the extra must not hide the pin."""
    _write_workspace(tmp_path, ("sample-extract[cli]>=0.6.0",))
    assert _internal_pin_skew(tmp_path) == {"pyproject.toml:sample-extract": (">=0.6.0", "0.5.0")}
