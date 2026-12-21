"""Latest-stable freshness: a stale pin is a gate failure, never a quiet warning."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import scripts.pin_verify as pv
from scripts.walk_primitives import read_file_text
from tests._ci_contract import REPORTING_JOBS, WORKFLOW_PATH
from tests._pin_helpers import _NEW_SHA, _SHA_A, _SHA_B, _install_gh, _registry_text, _routes


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "versions.toml"
    path.write_text(_registry_text(), encoding="utf-8")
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


_MOVED_TAG_ERROR = f"versions.toml: owner/stale v1.0.0 peels to {_NEW_SHA}, registry says {_SHA_A}"


def _refresh_mapping(*, stale_sha: str = _SHA_A) -> dict[str, object]:
    return {
        "repos/owner/current/git/ref/tags/v2.0.0": {"object": {"type": "commit", "sha": _SHA_B}},
        f"repos/owner/current/commits/{_SHA_B}": {"sha": _SHA_B},
        "repos/owner/stale/git/ref/tags/v1.0.0": {"object": {"type": "commit", "sha": stale_sha}},
        f"repos/owner/stale/commits/{stale_sha}": {"sha": stale_sha},
        "repos/moby/buildkit/git/ref/tags/v1.0.0": {"object": {"type": "tag", "sha": _SHA_A}},
        f"repos/moby/buildkit/git/tags/{_SHA_A}": {
            "tag": "v1.0.0",
            "object": {"type": "commit", "sha": _SHA_A},
        },
        f"repos/moby/buildkit/commits/{_SHA_A}": {
            "sha": _SHA_A,
            "commit": {"tree": {"sha": _SHA_A}},
        },
    }


def _refresh_endpoints(*, stale_sha: str = _SHA_A) -> list[str]:
    return [
        "repos/owner/current/git/ref/tags/v2.0.0",
        f"repos/owner/current/commits/{_SHA_B}",
        "repos/owner/stale/git/ref/tags/v1.0.0",
        f"repos/owner/stale/commits/{stale_sha}",
        "repos/moby/buildkit/git/ref/tags/v1.0.0",
        f"repos/moby/buildkit/git/tags/{_SHA_A}",
        f"repos/moby/buildkit/commits/{_SHA_A}",
    ]


def test_refresh_verifies_every_pin_and_prints_the_exact_quiet_line(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills mutant: refresh skipping the registry or altering the quiet success line."""
    log = _install_gh(monkeypatch, tmp_path, _refresh_mapping())
    assert pv.refresh_registry() == []
    assert _routes(log) == _refresh_endpoints()
    assert pv.main(["refresh"]) == 0
    assert capsys.readouterr().out == "registry verified upstream: 2 dependencies, buildkit v1.0.0\n"
    assert _routes(log) == _refresh_endpoints() * 2


def _assert_moved_tag_refresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log = _install_gh(monkeypatch, tmp_path, _refresh_mapping(stale_sha=_NEW_SHA))
    assert pv.refresh_registry() == [_MOVED_TAG_ERROR]
    assert _routes(log) == _refresh_endpoints(stale_sha=_NEW_SHA)


def test_refresh_names_dependency_version_peel_and_registry_sha_for_a_moved_tag(
    registry: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: dropping dependency, version, peel result or registry SHA from the error."""
    _assert_moved_tag_refresh(monkeypatch, tmp_path)


def test_refresh_checks_a_waived_dependency_with_exact_calls(
    registry: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: skipping an outdated_waivers entry during the upstream peel check."""
    registry.write_text(
        read_file_text(registry).replace(
            "[outdated_waivers]\n", '[outdated_waivers]\n"owner/stale" = "intentional hold"\n'
        ),
        encoding="utf-8",
    )
    _assert_moved_tag_refresh(monkeypatch, tmp_path)


def test_refresh_refuses_a_tag_that_cannot_be_peeled_without_a_commit_route(
    registry: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: treating a failed peel as current instead of reporting cannot peel."""
    mapping = _refresh_mapping()
    mapping["repos/owner/stale/git/ref/tags/v1.0.0"] = None
    log = _install_gh(monkeypatch, tmp_path, mapping)
    assert pv.refresh_registry() == ["versions.toml: cannot peel owner/stale v1.0.0"]
    assert _routes(log) == _refresh_endpoints()[:3] + _refresh_endpoints()[4:]


def test_refresh_requires_gh_on_path(registry: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: attempting network peels when gh is absent instead of refusing."""
    log = _install_gh(monkeypatch, tmp_path, {})
    monkeypatch.setenv("PATH", "")
    assert pv.refresh_registry() == ["pin-verify refresh requires gh on PATH"]
    assert _routes(log) == []


def test_rewrite_sites_unqualified_action_name_hits_value_error_fallback(
    registry: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: unqualified action name raises ValueError, caught at site rewrite."""
    monkeypatch.setattr(pv, "ROOT", tmp_path)
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "steps:\n      - uses: owner/stale@" + _SHA_A + " # v1.0.0\n      - uses: setup-python@v1 # v1.0.0\n",
        encoding="utf-8",
    )
    latest = {"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "1.0.0"}
    errors = pv.bump(
        lambda dep: latest[dep],
        lambda dep, _ver: _NEW_SHA if dep == "owner/stale" else None,
        vendor=lambda: [],
    )
    unqualified_errors = [e for e in errors if "unqualified action" in e]
    assert len(unqualified_errors) == 1
    assert "setup-python" in unqualified_errors[0]
    assert pv.load_registry()["owner/stale"] == ("1.1.0", _NEW_SHA)
    ci = (wf / "ci.yml").read_text(encoding="utf-8")
    assert "owner/stale@" + _NEW_SHA + " # v1.1.0" in ci
    assert "setup-python@v1" in ci
    assert "v1.1.0" in ci
