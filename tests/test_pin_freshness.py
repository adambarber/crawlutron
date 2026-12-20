"""Latest-stable freshness: a stale pin is a gate failure, never a quiet warning."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

import scripts.pin_verify as pv
import scripts.vendor_action_snapshots as vendor
from scripts.walk_primitives import read_file_text
from tests._ci_contract import REPORTING_JOBS, WORKFLOW_PATH

_SHA_A = "a" * 40
_SHA_B = "b" * 40
_NEW_SHA = "c" * 40
_NEW_SHA_C = "d" * 40


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "versions.toml"
    path.write_text(
        "[actions]\n"
        f'"owner/stale" = {{ version = "1.0.0", sha = "{_SHA_A}" }}\n'
        f'"owner/current" = {{ version = "2.0.0", sha = "{_SHA_B}" }}\n'
        "\n[buildkit]\n"
        'version = "v1.0.0"\n'
        f'tag_object = "{_SHA_A}"\n'
        f'commit = "{_SHA_A}"\n'
        f'tree = "{_SHA_A}"\n'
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
    latest = {"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "1.0.0"}
    errors = pv.outdated_pins(lambda dependency: latest[dependency])
    assert len(errors) == 1
    assert "versions.toml:2" in errors[0]
    assert "owner/stale" in errors[0]
    assert "1.0.0" in errors[0] and "1.1.0" in errors[0]


def test_current_pins_produce_no_errors(registry: Path) -> None:
    latest = {"owner/stale": "1.0.0", "owner/current": "2.0.0", "moby/buildkit": "1.0.0"}
    assert pv.outdated_pins(lambda dependency: latest[dependency]) == []


def test_a_waiver_suppresses_a_known_hold(registry: Path) -> None:
    registry.write_text(
        registry.read_text(encoding="utf-8").replace(
            "[outdated_waivers]\n", '[outdated_waivers]\n"owner/stale" = "intentional hold"\n'
        )
    )
    latest = {"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "1.0.0"}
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
    assert len(errors) == 3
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
        "\n[buildkit]\n"
        'version = "v1.0.0"\n'
        f'tag_object = "{_SHA_A}"\n'
        f'commit = "{_SHA_A}"\n'
        f'tree = "{_SHA_A}"\n'
        "\n[outdated_waivers]\n",
        encoding="utf-8",
    )
    stale = f"      - uses: owner/stale@{_SHA_A} # v1.0.0\n"
    current = f"      - uses: owner/current@{_SHA_B} # v2.0.0\n"
    (workflows / "ci.yml").write_text("steps:\n" + stale + current, encoding="utf-8")
    (workflows / "nightly.yml").write_text("steps:\n" + stale, encoding="utf-8")
    for name, sha in (("owner/stale", _SHA_A), ("owner/current", _SHA_B)):
        snapshot = pv.snapshot_path(name, sha, tmp_path)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text('{"inputs": {}}\n', encoding="utf-8")
    monkeypatch.setattr(vendor, "_manifest_at", lambda _action, _sha: ("action.yml", "inputs: {}\n"))
    monkeypatch.setattr(pv, "REGISTRY_PATH", registry)
    monkeypatch.setattr(pv, "ROOT", tmp_path)
    return tmp_path


def _fake_latest(**versions: str) -> Callable[[str], str | None]:
    return versions.get


def _fake_peel(**shas: str) -> Callable[[str, str], str | None]:
    return lambda name, version: shas.get(name)


_STALE_LATEST = {"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "1.0.0"}


def _bump(*, peel=None, latest=None, **kwargs):
    peel_map = {"owner/stale": _NEW_SHA} if peel is None else peel
    latest_map = _STALE_LATEST if latest is None else latest
    return pv.bump(_fake_latest(**latest_map), _fake_peel(**peel_map), **kwargs)


def _add_waiver(tree: Path, waiver: str) -> None:
    registry = tree / ".github" / "versions.toml"
    registry.write_text(
        registry.read_text(encoding="utf-8").replace(
            "[outdated_waivers]\n", f"[outdated_waivers]\n{waiver}\n"
        ),
        encoding="utf-8",
    )


def _snapshot(tree: Path) -> tuple[Path, Path, str, str]:
    registry = tree / ".github" / "versions.toml"
    ci = tree / ".github" / "workflows" / "ci.yml"
    return registry, ci, registry.read_text(encoding="utf-8"), ci.read_text(encoding="utf-8")


def test_bump_rewrites_registry_and_every_site(bump_tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    errors = _bump()
    assert errors == []
    assert pv.load_registry()["owner/stale"] == ("1.1.0", _NEW_SHA)
    assert pv.load_registry()["owner/current"] == ("2.0.0", _SHA_B)
    for name in ("ci.yml", "nightly.yml"):
        text = (bump_tree / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert f"owner/stale@{_NEW_SHA} # v1.1.0" in text
    ci = (bump_tree / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f"owner/current@{_SHA_B} # v2.0.0" in ci
    assert "owner/stale" in capsys.readouterr().out


def test_bump_self_verifies_after_writing(bump_tree: Path) -> None:
    latest = _fake_latest(**_STALE_LATEST)
    assert _bump() == []
    assert pv.verify_pins() == []
    assert pv.outdated_pins(latest) == []


def test_bump_leaves_waived_dependency_untouched(bump_tree: Path) -> None:
    _add_waiver(bump_tree, '"owner/stale" = "hold"')
    latest = _fake_latest(**{"owner/stale": "1.1.0", "owner/current": "2.1.0", "moby/buildkit": "1.0.0"})
    assert pv.bump(latest, _fake_peel(**{"owner/current": _NEW_SHA_C})) == []
    assert pv.load_registry()["owner/stale"] == ("1.0.0", _SHA_A)
    assert pv.load_registry()["owner/current"] == ("2.1.0", _NEW_SHA_C)
    ci = (bump_tree / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f"owner/stale@{_SHA_A} # v1.0.0" in ci


def test_failed_peel_aborts_without_any_write(bump_tree: Path) -> None:
    registry, ci, before_registry, before_ci = _snapshot(bump_tree)
    errors = _bump(peel={})
    assert any("cannot peel" in error for error in errors)
    assert registry.read_text(encoding="utf-8") == before_registry
    assert ci.read_text(encoding="utf-8") == before_ci


def test_unregistered_waiver_errors_without_writes(bump_tree: Path) -> None:
    _add_waiver(bump_tree, '"owner/ghost" = "why"')
    registry = bump_tree / ".github" / "versions.toml"
    before = read_file_text(registry)
    errors = _bump()
    assert any("unregistered waiver" in error for error in errors)
    assert registry.read_text(encoding="utf-8") == before


def test_dry_run_mutates_nothing(bump_tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry, ci, before_registry, before_ci = _snapshot(bump_tree)
    assert _bump(dry_run=True) == []
    assert registry.read_text(encoding="utf-8") == before_registry
    assert ci.read_text(encoding="utf-8") == before_ci
    assert "1.1.0" in capsys.readouterr().out


def test_main_accepts_bump_with_dry_run(bump_tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pv,
        "latest_version",
        _fake_latest(**{"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "1.0.0"}),
    )
    monkeypatch.setattr(pv, "peel_to_commit", _fake_peel(**{"owner/stale": _NEW_SHA}))
    assert pv.main(["bump", "--dry-run"]) == 0


def test_bump_never_rewrites_the_buildkit_pin(bump_tree: Path) -> None:
    """Kills bump-includes-buildkit: a stale buildkit pin is never rewritten or peeled."""
    registry = bump_tree / ".github" / "versions.toml"
    before = read_file_text(registry)
    block = before.split("[buildkit]\n", 1)[1].split("\n\n", 1)[0]
    peeled: list[tuple[str, str]] = []

    def peel(name: str, version: str) -> str | None:
        peeled.append((name, version))
        return _NEW_SHA if name == "owner/stale" else None

    latest = _fake_latest(**{"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "9.9.9"})
    errors = pv.bump(latest, peel)
    assert any("moby/buildkit is outdated" in error for error in errors)
    assert all("cannot peel" not in error for error in errors)
    assert "moby/buildkit" not in [name for name, _version in peeled]
    after = read_file_text(registry)
    assert after.split("[buildkit]\n", 1)[1].split("\n\n", 1)[0] == block


_MOVED_TAG_ERROR = f"versions.toml: owner/stale v1.0.0 peels to {_NEW_SHA}, registry says {_SHA_A}"


def _refresh(monkeypatch: pytest.MonkeyPatch, peel: Callable[[str, str], str | None]) -> list[str]:
    """Run refresh_registry with gh present and tag peeling stubbed at the seam."""
    monkeypatch.setattr(pv.shutil, "which", lambda _name: "/usr/bin/gh")
    monkeypatch.setattr(pv, "peel_to_commit", peel)
    return pv.refresh_registry()


def _moved_tag_errors(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Refresh errors when owner/stale's upstream tag moved to a new commit."""
    return _refresh(monkeypatch, _fake_peel(**{"owner/stale": _NEW_SHA, "owner/current": _SHA_B}))


def test_refresh_verifies_every_pin_and_prints_the_exact_quiet_line(
    registry: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: refresh skipping the registry or altering the quiet success line."""
    peel = _fake_peel(**{"owner/stale": _SHA_A, "owner/current": _SHA_B})
    assert _refresh(monkeypatch, peel) == []
    assert pv.main(["refresh"]) == 0
    assert capsys.readouterr().out == "registry verified upstream: 2 dependencies\n"


def test_refresh_names_dependency_version_peel_and_registry_sha_for_a_moved_tag(
    registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: dropping dependency, version, peel result or registry SHA from the error."""
    assert _moved_tag_errors(monkeypatch) == [_MOVED_TAG_ERROR]


def test_refresh_checks_a_waived_dependency(registry: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: skipping an outdated_waivers entry during the upstream peel check."""
    registry.write_text(
        read_file_text(registry).replace(
            "[outdated_waivers]\n", '[outdated_waivers]\n"owner/stale" = "intentional hold"\n'
        ),
        encoding="utf-8",
    )
    assert _moved_tag_errors(monkeypatch) == [_MOVED_TAG_ERROR]


def test_refresh_refuses_a_tag_that_cannot_be_peeled(registry: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: treating a failed peel as current instead of reporting cannot peel."""
    peel = _fake_peel(**{"owner/current": _SHA_B})
    assert _refresh(monkeypatch, peel) == ["versions.toml: cannot peel owner/stale v1.0.0"]


def test_refresh_requires_gh_on_path(registry: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: attempting network peels when gh is absent instead of refusing."""
    monkeypatch.setattr(pv.shutil, "which", lambda _name: None)
    assert pv.refresh_registry() == ["pin-verify refresh requires gh on PATH"]
