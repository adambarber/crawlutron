"""The pyproject license metadata is pinned to the modern PEP 639 form (#26)."""

from __future__ import annotations

import tomllib

from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT


def _project_field(field: str):
    return tomllib.loads((SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][field]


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


def _member_projects() -> dict[str, str]:
    """Every workspace member's distribution name mapped to its declared version."""
    members: dict[str, str] = {}
    for path in sorted(REPO_ROOT.glob("packages/*/pyproject.toml")) + sorted(
        REPO_ROOT.glob("apps/*/pyproject.toml")
    ):
        project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
        members[project["name"]] = project["version"]
    assert members, "no workspace members discovered; the pin check would green vacuously"
    return members


def test_root_member_pins_agree_with_the_member_versions() -> None:
    """A root dependency pin is the member's version, never a stale dev0 floor."""
    pins: dict[str, str] = {}
    for dependency in _project_field("dependencies"):
        name, _, floor = dependency.partition(">=")
        pins[name] = floor
    skew = {
        name: (pins.get(name), version)
        for name, version in _member_projects().items()
        if pins.get(name) != version
    }
    assert skew == {}, f"root pins disagree with member versions: {skew}"
