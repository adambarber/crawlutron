"""The vendored snapshot set equals the live pin set, both directions.

A pin bump that moves a snapshot's filename must not leave the retired file
behind, and nothing may add a snapshot no pin references.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

import scripts.pin_verify as pv
import scripts.vendor_action_snapshots as vendor
from tests._walk_primitives import discovered_files

_SHA_A = "a" * 40
_SHA_B = "b" * 40
_DEPENDENCY = "owner/stale"
_SITE = "      - uses: {dependency}@{sha} # v{version}\n"


def _pin_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    snapshot_shas: tuple[str, ...] = (_SHA_A,),
) -> Path:
    """A disposable pin surface: registry, one workflow site, and vendored snapshots."""
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    registry = tmp_path / ".github" / "versions.toml"
    registry.write_text(
        f'[actions]\n"{_DEPENDENCY}" = {{ version = "1.0.0", sha = "{_SHA_A}" }}\n\n[outdated_waivers]\n',
        encoding="utf-8",
    )
    site = _SITE.format(dependency=_DEPENDENCY, sha=_SHA_A, version="1.0.0")
    (workflows / "nightly.yml").write_text(f"steps:\n{site}", encoding="utf-8")
    for sha in snapshot_shas:
        snapshot = tmp_path / ".github" / "action-snapshots" / "owner" / "stale" / f"@{sha}.json"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text('{"inputs": {}}\n', encoding="utf-8")
    monkeypatch.setattr(pv, "REGISTRY_PATH", registry)
    monkeypatch.setattr(pv, "ROOT", tmp_path)
    return tmp_path


def _latest(version: str) -> Callable[[str], str | None]:
    return lambda _dependency: version


def _peel(sha: str) -> Callable[[str, str], str | None]:
    return lambda _name, _version: sha


def _contents(root: Path) -> dict[str, str]:
    """Every file body under the tree, keyed by relative path."""
    walked = discovered_files(root, "*", include_content=True)
    return {path.relative_to(root).as_posix(): text for path, text in walked.items()}


def test_a_filename_changing_bump_prunes_the_retired_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bump path itself deletes the old snapshot, before any vendoring step."""
    _pin_tree(tmp_path, monkeypatch)
    retired = pv.snapshot_path(_DEPENDENCY, _SHA_A)
    assert retired.is_file(), "the fixture's pinned snapshot is missing"
    assert pv.bump(_latest("1.1.0"), _peel(_SHA_B)) == []
    assert not retired.exists(), "the retired snapshot survived its pin bump"
    assert "pruned" in capsys.readouterr().out
    errors = pv.verify_snapshots()
    assert len(errors) == 1, errors
    assert "missing" in errors[0]


def test_one_atomic_bump_leaves_the_snapshot_set_equal_to_the_pin_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Registry, sites and snapshots move together: no orphan and nothing missing."""
    _pin_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(vendor, "_manifest_at", lambda _action, _sha: ("action.yml", "inputs: {}\n"))
    retired = pv.snapshot_path(_DEPENDENCY, _SHA_A)
    assert pv.bump(_latest("1.1.0"), _peel(_SHA_B), vendor=pv._vendor_snapshots) == []
    assert not retired.exists(), "the retired snapshot survived its pin bump"
    assert pv.snapshot_path(_DEPENDENCY, _SHA_B).is_file(), "the new pin was never vendored"
    assert pv.verify_snapshots() == []
    assert "pruned" in capsys.readouterr().out


def test_a_planted_orphan_snapshot_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreferenced snapshot reds the gate by name; deleting it goes green."""
    root = _pin_tree(tmp_path, monkeypatch)
    orphan = pv.snapshot_path(_DEPENDENCY, _SHA_B)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_text("{}\n", encoding="utf-8")
    errors = pv.verify_snapshots()
    assert len(errors) == 1, errors
    assert orphan.relative_to(root).as_posix() in errors[0]
    assert "orphan" in errors[0]
    orphan.unlink()
    assert pv.verify_snapshots() == []


def test_a_missing_snapshot_is_refused_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pin with no vendored manifest is refused, never silently unguarded."""
    root = _pin_tree(tmp_path, monkeypatch, snapshot_shas=())
    expected = pv.snapshot_path(_DEPENDENCY, _SHA_A)
    errors = pv.verify_snapshots()
    assert len(errors) == 1, errors
    assert expected.relative_to(root).as_posix() in errors[0]
    assert "missing" in errors[0]


def test_a_failed_vendoring_step_fails_the_atomic_bump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bump that leaves the snapshot set unequal is a failed command, not a print."""
    _pin_tree(tmp_path, monkeypatch)

    def vendor_nothing() -> list[str]:
        return []

    errors = pv.bump(_latest("1.1.0"), _peel(_SHA_B), vendor=vendor_nothing)
    assert errors, "the atomic bump reported success while a snapshot was missing"
    assert any("missing vendored snapshot" in error for error in errors), errors


def test_bumping_twice_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The prune path is idempotent: a settled tree is byte-identical on rerun."""
    root = _pin_tree(tmp_path, monkeypatch)
    assert pv.bump(_latest("1.1.0"), _peel(_SHA_B)) == []
    settled = _contents(root)
    assert pv.bump(_latest("1.1.0"), _peel(_SHA_B)) == []
    assert _contents(root) == settled


def test_the_vendorer_prunes_a_snapshot_no_pin_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regenerating through the vendor door leaves exactly the pinned set."""
    _pin_tree(tmp_path, monkeypatch, snapshot_shas=(_SHA_A, _SHA_B))
    monkeypatch.setattr(vendor, "_manifest_at", lambda _action, _sha: ("action.yml", "inputs: {}\n"))
    assert vendor.main() == 0
    assert not pv.snapshot_path(_DEPENDENCY, _SHA_B).exists()
    assert pv.snapshot_path(_DEPENDENCY, _SHA_A).is_file()


def test_the_committed_snapshot_set_equals_the_live_pin_set() -> None:
    """Both sides are derived: no committed orphan, no pinned action unvendored."""
    assert pv.verify_snapshots() == []
