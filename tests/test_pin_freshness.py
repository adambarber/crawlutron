"""Latest-stable freshness: a stale pin is a gate failure, never a quiet warning."""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

import scripts.pin_verify as pv
from scripts.walk_primitives import read_file_text
from tests._ci_contract import REPORTING_JOBS, WORKFLOW_PATH
from utils.paths import file_bytes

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


def _registry_text() -> str:
    return (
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


@pytest.fixture
def bump_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    registry = tmp_path / ".github" / "versions.toml"
    registry.write_text(_registry_text(), encoding="utf-8")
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


_STALE_LATEST = {"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "1.0.0"}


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
        ("moby/buildkit",),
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
    latest = _LatestSpy({"owner/stale": "1.1.0", "owner/current": "2.1.0", "moby/buildkit": "1.0.0"})
    peel = _PeelSpy({("owner/current", "2.1.0"): _NEW_SHA_C})
    assert _bump(latest=latest, peel=peel) == []
    assert pv.load_registry()["owner/stale"] == ("1.0.0", _SHA_A)
    assert pv.load_registry()["owner/current"] == ("2.1.0", _NEW_SHA_C)
    ci = (bump_tree / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f"owner/stale@{_SHA_A} # v1.0.0" in ci
    assert latest.calls == [("owner/current",), ("moby/buildkit",), ("owner/current",)]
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
    latest, peel = _stale_spies()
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


def test_bump_never_rewrites_the_buildkit_pin(bump_tree: Path) -> None:
    """Kills mutant bump-includes-buildkit: a stale buildkit pin is never rewritten or peeled."""
    registry = bump_tree / ".github" / "versions.toml"
    before = read_file_text(registry)
    block = before.split("[buildkit]\n", 1)[1].split("\n\n", 1)[0]
    latest = _LatestSpy({"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "9.9.9"})
    peel = _PeelSpy({("owner/stale", "1.1.0"): _NEW_SHA})
    errors = _bump(latest=latest, peel=peel)
    assert any("moby/buildkit is outdated" in error for error in errors)
    assert all("cannot peel" not in error for error in errors)
    assert all(name != "moby/buildkit" for name, _version in peel.calls)
    after = read_file_text(registry)
    assert after.split("[buildkit]\n", 1)[1].split("\n\n", 1)[0] == block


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


@pytest.mark.parametrize(
    ("registry_newline", "site_newline", "final_newline"),
    [("\r\n", "\r\n", True), ("\r\n", "\r\n", False), ("\n", "\r\n", True), ("\r\n", "\n", True)],
    ids=["crlf-both", "crlf-no-final", "lf-registry", "lf-site"],
)
def test_bump_preserves_line_endings_and_final_newline_state(
    bump_tree: Path, registry_newline: str, site_newline: str, final_newline: bool
) -> None:
    """Kills mutants M-PIN-TEXTMODE and M-PIN-HARDCODED-NEWLINE: byte-mode rewrites only."""
    registry = bump_tree / ".github" / "versions.toml"
    registry.write_bytes(_registry_text().replace("\n", registry_newline).encode("utf-8"))
    ci = bump_tree / ".github" / "workflows" / "ci.yml"
    nightly = bump_tree / ".github" / "workflows" / "nightly.yml"
    site_stale = f"      - uses: owner/stale@{_SHA_A}"
    site_current = f"      - uses: owner/current@{_SHA_B} # v2.0.0"
    tail = site_newline if final_newline else ""
    ci.write_bytes(f"steps:{site_newline}{site_stale} # v1.0.0{site_newline}{site_current}{tail}".encode())
    nightly.write_bytes(f"steps:{site_newline}{site_stale}{tail}".encode())
    assert _bump() == []
    expected_registry = _registry_text().replace(
        f'version = "1.0.0", sha = "{_SHA_A}"',
        f'version = "1.1.0", sha = "{_NEW_SHA}"',
    )
    assert file_bytes(registry) == expected_registry.replace("\n", registry_newline).encode()
    expected_stale = site_stale.replace(_SHA_A, f"{_NEW_SHA} # v1.1.0")
    assert (
        file_bytes(ci) == (f"steps:{site_newline}{expected_stale}{site_newline}{site_current}{tail}").encode()
    )
    assert file_bytes(nightly) == f"steps:{site_newline}{expected_stale}{tail}".encode()


_MOVED_TAG_ERROR = f"versions.toml: owner/stale v1.0.0 peels to {_NEW_SHA}, registry says {_SHA_A}"


def _install_gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mapping: dict[str, object]) -> Path:
    bin_dir = tmp_path / "gh-bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "gh-routes.log"
    log.write_text("", encoding="utf-8")
    lines = [
        "#!/bin/sh",
        f"printf '%s\\n' \"$2\" >> {shlex.quote(str(log))}",
        'case "$2" in',
    ]
    for endpoint, payload in mapping.items():
        rendered = json.dumps(payload)
        lines.append(f"  {shlex.quote(endpoint)}) printf '%s' {shlex.quote(rendered)} ;;")
    lines.extend(["  *) printf 'unexpected gh endpoint: %s\\n' \"$2\" >&2; exit 1 ;;", "esac"])
    executable = bin_dir / "gh"
    executable.write_text("\n".join(lines) + "\n", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return log


def _routes(log: Path) -> list[str]:
    return read_file_text(log).splitlines()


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


def test_main_bump_dry_run_reads_latest_and_peel_through_the_real_gh_route(
    bump_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills mutant: main wiring the wrong latest/peel callables into bump."""
    mapping: dict[str, object] = {
        "repos/owner/current/tags?per_page=100": [{"name": "v2.0.0"}],
        "repos/owner/stale/tags?per_page=100": [{"name": "v1.1.0"}, {"name": "v1.0.0"}],
        "repos/owner/stale/git/ref/tags/v1.1.0": {"object": {"type": "commit", "sha": _NEW_SHA}},
        f"repos/owner/stale/commits/{_NEW_SHA}": {"sha": _NEW_SHA},
    }
    log = _install_gh(monkeypatch, tmp_path, mapping)
    assert pv.main(["bump", "--dry-run"]) == 0
    assert _routes(log) == [
        "repos/owner/current/tags?per_page=100",
        "repos/owner/stale/tags?per_page=100",
        "repos/owner/stale/git/ref/tags/v1.1.0",
        f"repos/owner/stale/commits/{_NEW_SHA}",
    ]
    assert capsys.readouterr().out.splitlines()[-1] == "pins would be current after bump: 2 dependencies"
