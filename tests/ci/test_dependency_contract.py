"""Derived dependency-contract front door.

Manifest pins agree with uv.lock; no exact literal for a grouped dependency in
the CI surface. Inputs are derived from utils.paths and dependabot.yml.
"""

from __future__ import annotations

from tests._manifest_contract import (
    ci_contract_surface_files,
    grouped_exact_literals_in_surface,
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


def test_ci_contract_surface_derives_member_files() -> None:
    """The CI contract surface covers tests/ci/*.py and each member's test_public_api.py.

    Member test homes are derived from the uv manifest, never hand-listed, so a
    new workspace member is covered automatically.
    """
    files = ci_contract_surface_files()
    names = {path.relative_to(REPO_ROOT).as_posix() for path in files}
    assert "tests/ci/test_dependabot_contract.py" in names
    assert "packages/safe-url/tests/test_public_api.py" in names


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


def test_manifest_exact_pins_fail_closed_on_cross_manifest_conflict(tmp_path) -> None:
    """Two manifests pinning the same distribution to different versions fail closed.

    Mutant: silent overwrite in manifest_exact_pins lets the conflict pass.
    This test must red on that mutant.
    """
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "root"\nversion = "0.1.0"\ndependencies = ["foo==1.0.0"]\n'
        '\n[tool.uv.workspace]\nmembers = ["members/*"]\n'
    )
    members = root / "members"
    members.mkdir()
    member = members / "pkg-a"
    member.mkdir()
    (member / "pyproject.toml").write_text(
        '[project]\nname = "pkg-a"\nversion = "0.1.0"\ndependencies = ["foo==2.0.0"]\n'
    )
    from tests._manifest_contract import manifest_exact_pins

    try:
        manifest_exact_pins(base=root)
    except AssertionError as exc:
        message = str(exc)
        assert "foo" in message
        assert "1.0.0" in message
        assert "2.0.0" in message
        return
    raise AssertionError("manifest_exact_pins did not fail closed on cross-manifest conflict")


def test_grouped_exact_literals_reported_at_file_and_line(tmp_path) -> None:
    """A planted grouped exact literal is reported at file:line.

    Mutant: the grouped-name check not gating the scan returns empty.
    This test must red on that mutant.
    """
    root = tmp_path / "workspace"
    root.mkdir()
    name = "httpx"
    version = "0.27.0"
    pin = name + "==" + version
    (root / "pyproject.toml").write_text(
        '[project]\nname = "root"\nversion = "0.1.0"\ndependencies = ["' + pin + '"]\n'
        "\n[tool.uv.workspace]\nmembers = []\n"
    )
    (root / ".github").mkdir()
    (root / ".github" / "dependabot.yml").write_text(
        'version: 2\nupdates:\n  - package-ecosystem: "uv"\n    directory: "/"\n'
        '    groups:\n      crawlutron-deps:\n        patterns: ["*"]\n'
        '        exclude-patterns: ["mutmut"]\n'
    )
    ci_dir = root / "tests" / "ci"
    ci_dir.mkdir(parents=True)
    (ci_dir / "test_foo.py").write_text('"""' + pin + ' is a grouped dependency pin."""\n')
    from tests._manifest_contract import grouped_exact_literals_in_surface

    findings = grouped_exact_literals_in_surface(base=root)
    assert (ci_dir / "test_foo.py", 1, pin) in findings
