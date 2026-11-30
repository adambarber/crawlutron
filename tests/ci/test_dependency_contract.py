"""Derived dependency-contract front door.

Manifest pins agree with uv.lock; no exact literal for a grouped dependency in
the CI surface. Inputs are derived from utils.paths and dependabot.yml.
"""

from __future__ import annotations

from tests._manifest_contract import (
    ci_contract_surface_files,
    grouped_exact_literals_in_surface,
    grouped_pin_names,
    manifest_exact_pins,
    uv_lock_pins,
)
from tests.chokepoint_paths import REPO_ROOT, relative_posix

SERVICE_ROOT = REPO_ROOT


def test_manifest_exact_pins_agree_with_uv_lock() -> None:
    """Every exact ``name==version`` manifest pin must be present at the same version in uv.lock.

    Fails closed naming the manifest and distribution; no network, no uv
    subprocess, no install.
    """
    pins = manifest_exact_pins()
    lock = uv_lock_pins()
    bad = [
        (name, version, manifest, lock.get(name))
        for name, (version, manifest) in pins.items()
        if lock.get(name) != version
    ]
    assert not bad, "\n".join(
        f"{manifest}: {name}=={version} is not pinned at the same version in uv.lock (lock: {got})"
        for name, version, manifest, got in bad
    )


def test_no_exact_version_literals_for_grouped_dependencies() -> None:
    """A grouped exact-pinned distribution has no exact literal in the CI surface.

    Dependabot manages grouped pins; a literal here drifts from the lock.
    """
    findings = grouped_exact_literals_in_surface()
    assert not findings, "\n".join(
        f"{relative_posix(path)}:{line}: exact-version literal {literal!r} for a "
        "grouped dependency; derive the pin from the manifest instead"
        for path, line, literal in findings
    )


def test_mutmut_excluded_from_bulk_group() -> None:
    """mutmut is excluded from the bulk group, so its exact pin is not grouped.

    Dependabot gives mutmut its own PR rather than bulking it with crawlutron-deps.
    """
    assert "mutmut" not in grouped_pin_names()


def test_ci_contract_surface_derives_member_files() -> None:
    """The CI contract surface covers tests/ci/*.py and each member's test_public_api.py.

    Member test homes are derived from the uv manifest, never hand-listed, so a
    new workspace member is covered automatically.
    """
    files = ci_contract_surface_files()
    names = {path.relative_to(REPO_ROOT).as_posix() for path in files}
    assert "tests/ci/test_dependabot_contract.py" in names
    assert "packages/safe-url/tests/test_public_api.py" in names


def test_grouped_pins_are_manifest_pins() -> None:
    """Every grouped distribution carries an exact manifest pin."""
    pins = manifest_exact_pins()
    for name in grouped_pin_names():
        assert name in pins, f"{name} is grouped but has no exact manifest pin"


def test_duplicate_lock_entries_fail_closed(tmp_path) -> None:
    """uv_lock_pins raises when uv.lock holds one distribution at two versions.

    Mutant: remove the duplicate-key check in uv_lock_pins (silent setdefault
    takes the first). This test must red on that mutant.
    """
    from tests._manifest_contract import uv_lock_pins

    lock = tmp_path / "uv.lock"
    lock.write_text(
        '[[package]]\nname = "example-pkg"\nversion = "1.0.0"\n'
        '\n[[package]]\nname = "example-pkg"\nversion = "2.0.0"\n'
    )
    try:
        uv_lock_pins(base=tmp_path)
    except AssertionError as exc:
        assert "example-pkg" in str(exc)
        return
    raise AssertionError("uv_lock_pins did not fail closed on duplicate lock entries")


def test_non_grouped_pin_not_falsely_refused() -> None:
    """mutmut is a manifest pin but excluded from the bulk group, so its exact
    literal is never flagged by the grouped-literal scan."""
    assert "mutmut" not in grouped_pin_names()
    findings = grouped_exact_literals_in_surface()
    for _path, _line, literal in findings:
        assert literal.split("==", 1)[0] != "mutmut", literal
