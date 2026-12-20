"""Latest-stable freshness: a stale pin is a gate failure, never a quiet warning."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

import scripts.pin_verify as pv
from scripts.walk_primitives import read_file_text
from tests._ci_contract import REPORTING_JOBS, WORKFLOW_PATH

_SHA_A = "a" * 40
_SHA_B = "b" * 40
_NEW_SHA = "c" * 40
_NEW_SHA_C = "d" * 40


class _LatestSpy:
    """Latest-version callable keyed by dependency, recording exact one-tuple calls."""

    def __init__(self, versions: dict[str, str | None]) -> None:
        self.versions = versions
        self.calls: list[tuple[str]] = []

    def __call__(self, dependency: str) -> str | None:
        self.calls.append((dependency,))
        return self.versions.get(dependency)


class _PeelSpy:
    """Peel callable keyed by (dependency, version), recording exact two-tuple calls."""

    def __init__(self, commits: dict[tuple[str, str], str | None]) -> None:
        self.commits = commits
        self.calls: list[tuple[str, str]] = []

    def __call__(self, dependency: str, version: str) -> str | None:
        self.calls.append((dependency, version))
        return self.commits.get((dependency, version))


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "versions.toml"
    path.write_text(
        "[actions]\n"
        f'"owner/stale" = {{ version = "1.0.0", sha = "{_SHA_A}" }}\n'
        f'"owner/current" = {{ version = "2.0.0", sha = "{_SHA_B}" }}\n'
        "\n[outdated_waivers]\n"
    )
    monkeypatch.setattr(pv, "REGISTRY_PATH", path)
    return path


def test_numeric_versions_parse_and_prereleases_do_not() -> None:
    assert pv.parse_version("v4.0.3") == (4, 0, 3)
    assert pv.parse_version("4") == (4,)
    assert pv.parse_version("v1.2.3-rc1") is None
    assert pv.parse_version("codeql-bundle-v2.27.5") is None


def test_latest_stable_tag_ignores_prereleases_and_non_version_tags() -> None:
    tags = ["v1.0.0", "v2.0.0", "v2.1.0-rc1", "codeql-bundle-v2.27.5"]
    assert pv.latest_stable_tag(tags) == "v2.0.0"


def test_a_stale_pin_is_named_with_file_line_and_both_versions(registry: Path) -> None:
    latest = {"owner/stale": "1.1.0", "owner/current": "2.0.0"}
    errors = pv.outdated_pins(lambda dependency: latest[dependency])
    assert len(errors) == 1
    assert "versions.toml:2" in errors[0]
    assert "owner/stale" in errors[0]
    assert "1.0.0" in errors[0] and "1.1.0" in errors[0]


def test_current_pins_produce_no_errors(registry: Path) -> None:
    latest = {"owner/stale": "1.0.0", "owner/current": "2.0.0"}
    assert pv.outdated_pins(lambda dependency: latest[dependency]) == []


def test_a_waiver_suppresses_a_known_hold(registry: Path) -> None:
    registry.write_text(
        registry.read_text(encoding="utf-8").replace(
            "[outdated_waivers]\n", '[outdated_waivers]\n"owner/stale" = "intentional hold"\n'
        )
    )
    latest = {"owner/stale": "1.1.0", "owner/current": "2.0.0"}
    assert pv.outdated_pins(lambda dependency: latest[dependency]) == []


def test_an_unregistered_waiver_is_refused(registry: Path) -> None:
    registry.write_text(
        registry.read_text(encoding="utf-8").replace(
            "[outdated_waivers]\n", '[outdated_waivers]\n"owner/ghost" = "why"\n'
        )
    )
    errors = pv.outdated_pins(lambda dependency: "1.0.0")
    assert any("unregistered waiver" in error for error in errors)


def test_an_unknown_latest_version_fails_closed(registry: Path) -> None:
    errors = pv.outdated_pins(lambda _dependency: None)
    assert len(errors) == 2
    assert all("cannot determine latest" in error for error in errors)


def test_pinfreshness_is_a_required_pr_job() -> None:
    document = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    jobs = document["jobs"]
    assert "pin-freshness" in jobs
    assert "pin-freshness" in jobs["required"]["needs"]
    assert "pin-freshness" in REPORTING_JOBS, "the derived gate set must still classify it as a gate"
    runs = " ".join(step.get("run", "") for step in jobs["pin-freshness"]["steps"])
    assert "pin_verify outdated" in runs


@pytest.fixture
def bump_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    registry = tmp_path / ".github" / "versions.toml"
    registry.write_text(
        "[actions]\n"
        f'"owner/stale" = {{ version = "1.0.0", sha = "{_SHA_A}" }}\n'
        f'"owner/current" = {{ version = "2.0.0", sha = "{_SHA_B}" }}\n'
        "\n[outdated_waivers]\n",
        encoding="utf-8",
    )
    stale = f"      - uses: owner/stale@{_SHA_A} # v1.0.0\n"
    current = f"      - uses: owner/current@{_SHA_B} # v2.0.0\n"
    (workflows / "ci.yml").write_text("steps:\n" + stale + current, encoding="utf-8")
    (workflows / "nightly.yml").write_text("steps:\n" + stale, encoding="utf-8")
    for name, sha in (("owner/stale", _SHA_A), ("owner/current", _SHA_B)):
        _write_snapshot(name, sha, tmp_path)
    monkeypatch.setattr(pv, "REGISTRY_PATH", registry)
    monkeypatch.setattr(pv, "ROOT", tmp_path)
    return tmp_path


def _write_snapshot(action: str, sha: str, root: Path | None = None) -> None:
    snapshot = pv.snapshot_path(action, sha, root)
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text('{"inputs": {}}\n', encoding="utf-8")


def _disk_vendor() -> Callable[[], list[str]]:
    """The public bump vendor seam writing every pinned snapshot onto the test disk."""

    def vendor() -> list[str]:
        for action, sha in pv.pinned_sites():
            _write_snapshot(action, sha, pv.ROOT)
        return []

    return vendor


_STALE_LATEST = {"owner/stale": "1.1.0", "owner/current": "2.0.0"}


def _bump(
    *,
    peel: _PeelSpy | None = None,
    latest: _LatestSpy | None = None,
    dry_run: bool = False,
) -> list[str]:
    latest_spy = _LatestSpy(dict(_STALE_LATEST)) if latest is None else latest
    peel_spy = _PeelSpy({("owner/stale", "1.1.0"): _NEW_SHA}) if peel is None else peel
    return pv.bump(latest_spy, peel_spy, dry_run=dry_run, vendor=_disk_vendor())


def _add_waiver(tree: Path, waiver: str) -> None:
    registry = tree / ".github" / "versions.toml"
    registry.write_text(
        registry.read_text(encoding="utf-8").replace(
            "[outdated_waivers]\n", f"[outdated_waivers]\n{waiver}\n"
        ),
        encoding="utf-8",
    )


def _stale_spies() -> tuple[_LatestSpy, _PeelSpy]:
    return _LatestSpy(dict(_STALE_LATEST)), _PeelSpy({("owner/stale", "1.1.0"): _NEW_SHA})


def _assert_stale_bump_calls(latest: _LatestSpy, peel: _PeelSpy) -> None:
    assert latest.calls == [("owner/current",), ("owner/stale",)]
    assert peel.calls == [("owner/stale", "1.1.0")]


def _snapshot(tree: Path) -> tuple[Path, Path, str, str]:
    registry = tree / ".github" / "versions.toml"
    ci = tree / ".github" / "workflows" / "ci.yml"
    return registry, ci, registry.read_text(encoding="utf-8"), ci.read_text(encoding="utf-8")


def test_bump_rewrites_registry_and_every_site_with_exact_calls(
    bump_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: bumping without peeling the exact (dependency, latest) pair."""
    latest, peel = _stale_spies()
    assert _bump(latest=latest, peel=peel) == []
    assert pv.load_registry()["owner/stale"] == ("1.1.0", _NEW_SHA)
    assert pv.load_registry()["owner/current"] == ("2.0.0", _SHA_B)
    for name in ("ci.yml", "nightly.yml"):
        text = (bump_tree / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert f"owner/stale@{_NEW_SHA} # v1.1.0" in text
    ci = (bump_tree / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f"owner/current@{_SHA_B} # v2.0.0" in ci
    assert "owner/stale" in capsys.readouterr().out
    assert latest.calls == [
        ("owner/current",),
        ("owner/stale",),
        ("owner/current",),
        ("owner/stale",),
    ]
    assert peel.calls == [("owner/stale", "1.1.0")]
    assert pv.snapshot_path("owner/stale", _NEW_SHA).is_file()
    assert not pv.snapshot_path("owner/stale", _SHA_A).exists()


def test_bump_self_verifies_after_writing(bump_tree: Path) -> None:
    assert _bump() == []
    assert pv.verify_pins() == []
    assert pv.outdated_pins(_LatestSpy(dict(_STALE_LATEST))) == []


def test_bump_leaves_waived_dependency_untouched_with_exact_calls(bump_tree: Path) -> None:
    """Kills mutant: querying or pelling a waived dependency."""
    _add_waiver(bump_tree, '"owner/stale" = "hold"')
    latest = _LatestSpy({"owner/stale": "1.1.0", "owner/current": "2.1.0"})
    peel = _PeelSpy({("owner/current", "2.1.0"): _NEW_SHA_C})
    assert _bump(latest=latest, peel=peel) == []
    assert pv.load_registry()["owner/stale"] == ("1.0.0", _SHA_A)
    assert pv.load_registry()["owner/current"] == ("2.1.0", _NEW_SHA_C)
    ci = (bump_tree / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f"owner/stale@{_SHA_A} # v1.0.0" in ci
    assert latest.calls == [("owner/current",), ("owner/current",)]
    assert peel.calls == [("owner/current", "2.1.0")]


def test_bump_peels_the_latest_version_not_the_registry_version(bump_tree: Path) -> None:
    """Kills mutant: peel(name, current_version) instead of peel(name, latest)."""
    latest, peel = _stale_spies()
    assert _bump(latest=latest, peel=peel) == []
    assert peel.calls == [("owner/stale", "1.1.0")]
    assert ("owner/stale", "1.0.0") not in peel.calls


def test_failed_peel_aborts_without_any_write_with_exact_calls(bump_tree: Path) -> None:
    """Kills mutant: writing registry/sites before every peel resolves."""
    registry, ci, before_registry, before_ci = _snapshot(bump_tree)
    latest = _LatestSpy(dict(_STALE_LATEST))
    peel = _PeelSpy({})
    errors = _bump(latest=latest, peel=peel)
    assert any("cannot peel" in error for error in errors)
    assert registry.read_text(encoding="utf-8") == before_registry
    assert ci.read_text(encoding="utf-8") == before_ci
    _assert_stale_bump_calls(latest, peel)


def test_unregistered_waiver_errors_without_writes_and_exact_calls(bump_tree: Path) -> None:
    _add_waiver(bump_tree, '"owner/ghost" = "why"')
    registry = bump_tree / ".github" / "versions.toml"
    before = registry.read_text(encoding="utf-8")
    latest = _LatestSpy(dict(_STALE_LATEST))
    peel = _PeelSpy({("owner/stale", "1.1.0"): _NEW_SHA})
    errors = _bump(latest=latest, peel=peel)
    assert any("unregistered waiver" in error for error in errors)
    assert registry.read_text(encoding="utf-8") == before
    assert latest.calls == [("owner/current",), ("owner/stale",)]
    assert peel.calls == []


def test_dry_run_mutates_nothing_with_exact_calls(
    bump_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: dry-run writing files or peeling a non-outdated dependency."""
    registry, ci, before_registry, before_ci = _snapshot(bump_tree)
    latest, peel = _stale_spies()
    assert _bump(latest=latest, peel=peel, dry_run=True) == []
    assert registry.read_text(encoding="utf-8") == before_registry
    assert ci.read_text(encoding="utf-8") == before_ci
    assert "1.1.0" in capsys.readouterr().out
    _assert_stale_bump_calls(latest, peel)


def test_main_accepts_bump_with_dry_run_and_exact_spies(
    bump_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: main wiring the wrong latest/peel callables into bump."""
    latest, peel = _stale_spies()
    monkeypatch.setattr(pv, "latest_version", latest)
    monkeypatch.setattr(pv, "peel_to_commit", peel)
    assert pv.main(["bump", "--dry-run"]) == 0
    _assert_stale_bump_calls(latest, peel)


_MOVED_TAG_ERROR = f"versions.toml: owner/stale v1.0.0 peels to {_NEW_SHA}, registry says {_SHA_A}"
_REFRESH_CALLS = [("owner/current", "2.0.0"), ("owner/stale", "1.0.0")]


def _refresh(monkeypatch: pytest.MonkeyPatch, peel: _PeelSpy) -> list[str]:
    """Run refresh_registry with gh present and the peel spy at the seam."""
    monkeypatch.setattr(pv.shutil, "which", lambda _name: "/usr/bin/gh")
    monkeypatch.setattr(pv, "peel_to_commit", peel)
    return pv.refresh_registry()


def _moved_tag_errors(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], _PeelSpy]:
    """Refresh errors when owner/stale's upstream tag moved to a new commit."""
    peel = _PeelSpy({("owner/stale", "1.0.0"): _NEW_SHA, ("owner/current", "2.0.0"): _SHA_B})
    return _refresh(monkeypatch, peel), peel


def test_refresh_verifies_every_pin_and_prints_the_exact_quiet_line(
    registry: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: refresh skipping the registry or altering the quiet success line."""
    peel = _PeelSpy({("owner/stale", "1.0.0"): _SHA_A, ("owner/current", "2.0.0"): _SHA_B})
    assert _refresh(monkeypatch, peel) == []
    assert peel.calls == _REFRESH_CALLS
    assert pv.main(["refresh"]) == 0
    assert capsys.readouterr().out == "registry verified upstream: 2 dependencies\n"
    assert peel.calls == _REFRESH_CALLS * 2


def test_refresh_names_dependency_version_peel_and_registry_sha_for_a_moved_tag(
    registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: dropping dependency, version, peel result or registry SHA from the error."""
    errors, peel = _moved_tag_errors(monkeypatch)
    assert errors == [_MOVED_TAG_ERROR]
    assert peel.calls == _REFRESH_CALLS


def test_refresh_checks_a_waived_dependency_with_exact_calls(
    registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: skipping an outdated_waivers entry during the upstream peel check."""
    registry.write_text(
        read_file_text(registry).replace(
            "[outdated_waivers]\n", '[outdated_waivers]\n"owner/stale" = "intentional hold"\n'
        ),
        encoding="utf-8",
    )
    errors, peel = _moved_tag_errors(monkeypatch)
    assert errors == [_MOVED_TAG_ERROR]
    assert peel.calls == _REFRESH_CALLS


def test_refresh_refuses_a_tag_that_cannot_be_peeled_with_exact_calls(
    registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: treating a failed peel as current instead of reporting cannot peel."""
    peel = _PeelSpy({("owner/current", "2.0.0"): _SHA_B})
    assert _refresh(monkeypatch, peel) == ["versions.toml: cannot peel owner/stale v1.0.0"]
    assert peel.calls == _REFRESH_CALLS


def test_refresh_requires_gh_on_path(registry: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: attempting network peels when gh is absent instead of refusing."""
    peel = _PeelSpy({})
    monkeypatch.setattr(pv.shutil, "which", lambda _name: None)
    monkeypatch.setattr(pv, "peel_to_commit", peel)
    assert pv.refresh_registry() == ["pin-verify refresh requires gh on PATH"]
    assert peel.calls == []


def test_bump_refuses_a_registry_entry_not_spelled_as_an_inline_table(bump_tree: Path) -> None:
    """Kills mutant: hand-scanning registry lines instead of refusing a non-inline entry."""
    registry = bump_tree / ".github" / "versions.toml"
    registry.write_text(
        "[actions]\n"
        f'"owner/current" = {{ version = "2.0.0", sha = "{_SHA_B}" }}\n'
        f'[actions."owner/stale"]\nversion = "1.0.0"\nsha = "{_SHA_A}"\n'
        "\n[outdated_waivers]\n",
        encoding="utf-8",
    )
    before = read_file_text(registry)
    with pytest.raises(ValueError) as raised:
        _bump()
    assert str(raised.value) == "versions.toml: [actions] inline entry 'owner/stale' is missing"
    assert read_file_text(registry) == before
