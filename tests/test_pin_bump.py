"""Bump behavior: exact peels, site rewrites, line-end preservation, buildkit exclusion."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

import scripts.pin_verify as pv
from scripts.walk_primitives import read_file_text
from tests._pin_helpers import _install_gh, _registry_text, _routes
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


def test_bump_rewrites_registry_and_every_site_with_exact_calls(
    bump_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutants M-PIN-REGISTRY-BYTES and M-PIN-SITE-BYTES with exact bytes and output."""
    latest, peel = _stale_spies()
    assert _bump(latest=latest, peel=peel) == []
    registry = bump_tree / ".github" / "versions.toml"
    assert file_bytes(registry) == _registry_text().replace(
        f'version = "1.0.0", sha = "{_SHA_A}"', f'version = "1.1.0", sha = "{_NEW_SHA}"'
    ).encode("utf-8")
    workflows = bump_tree / ".github" / "workflows"
    expected_ci = (
        f"steps:\n      - uses: owner/stale@{_NEW_SHA} # v1.1.0\n"
        f"      - uses: owner/current@{_SHA_B} # v2.0.0\n"
    )
    expected_nightly = f"steps:\n      - uses: owner/stale@{_NEW_SHA} # v1.1.0\n"
    assert (workflows / "ci.yml").read_text(encoding="utf-8") == expected_ci
    assert (workflows / "nightly.yml").read_text(encoding="utf-8") == expected_nightly
    assert file_bytes(workflows / "ci.yml") == expected_ci.encode("utf-8")
    assert file_bytes(workflows / "nightly.yml") == expected_nightly.encode("utf-8")
    assert capsys.readouterr().out == (
        f"owner/stale: v1.0.0@{_SHA_A} -> v1.1.0@{_NEW_SHA}\n"
        f"pruned orphan snapshot .github/action-snapshots/owner/stale/@{_SHA_A}.json\n"
    )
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


def test_bump_leaves_waived_dependency_untouched_with_exact_calls(
    bump_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-PIN-WAIVED-BYTES: querying, peeling or rewriting a waived dependency."""
    _add_waiver(bump_tree, '"owner/stale" = "hold"')
    latest = _LatestSpy({"owner/stale": "1.1.0", "owner/current": "2.1.0", "moby/buildkit": "1.0.0"})
    peel = _PeelSpy({("owner/current", "2.1.0"): _NEW_SHA_C})
    assert _bump(latest=latest, peel=peel) == []
    waived_registry = bump_tree / ".github" / "versions.toml"
    assert file_bytes(waived_registry) == (
        _registry_text()
        .replace("\n[outdated_waivers]\n", '\n[outdated_waivers]\n"owner/stale" = "hold"\n')
        .replace(f'version = "2.0.0", sha = "{_SHA_B}"', f'version = "2.1.0", sha = "{_NEW_SHA_C}"')
    ).encode("utf-8")
    workflows = bump_tree / ".github" / "workflows"
    expected_ci = (
        f"steps:\n      - uses: owner/stale@{_SHA_A} # v1.0.0\n"
        f"      - uses: owner/current@{_NEW_SHA_C} # v2.1.0\n"
    )
    assert (workflows / "ci.yml").read_text(encoding="utf-8") == expected_ci
    assert file_bytes(workflows / "ci.yml") == expected_ci.encode("utf-8")
    assert capsys.readouterr().out == (
        f"owner/current: v2.0.0@{_SHA_B} -> v2.1.0@{_NEW_SHA_C}\n"
        f"pruned orphan snapshot .github/action-snapshots/owner/current/@{_SHA_B}.json\n"
    )
    assert latest.calls == [("owner/current",), ("moby/buildkit",), ("owner/current",)]
    assert peel.calls == [("owner/current", "2.1.0")]


def test_bump_peels_the_latest_version_not_the_registry_version(bump_tree: Path) -> None:
    """Kills mutant: peel(name, current_version) instead of peel(name, latest)."""
    latest, peel = _stale_spies()
    assert _bump(latest=latest, peel=peel) == []
    assert peel.calls == [("owner/stale", "1.1.0")]
    assert ("owner/stale", "1.0.0") not in peel.calls


def test_failed_peel_aborts_without_any_write_with_exact_calls(bump_tree: Path) -> None:
    """Kills mutant M-PIN-PEEL-MESSAGE: writing before peel resolves or changing the refusal."""
    registry, ci, before_registry, before_ci = _snapshot(bump_tree)
    latest = _LatestSpy(dict(_STALE_LATEST))
    peel = _PeelSpy({})
    errors = _bump(latest=latest, peel=peel)
    assert errors == ["owner/stale: cannot peel v1.1.0 to a commit"]
    assert registry.read_text(encoding="utf-8") == before_registry
    assert ci.read_text(encoding="utf-8") == before_ci
    _assert_stale_bump_calls(latest, peel)


def test_unregistered_waiver_errors_without_writes_and_exact_calls(bump_tree: Path) -> None:
    """Kills mutant M-PIN-WAIVER-MESSAGE: the exact unregistered-waiver refusal and no writes."""
    _add_waiver(bump_tree, '"owner/ghost" = "why"')
    registry = bump_tree / ".github" / "versions.toml"
    before = registry.read_text(encoding="utf-8")
    latest, peel = _stale_spies()
    errors = _bump(latest=latest, peel=peel)
    assert errors == ["versions.toml: unregistered waiver owner/ghost"]
    assert registry.read_text(encoding="utf-8") == before
    assert latest.calls == [("owner/current",), ("owner/stale",)]
    assert peel.calls == []


def test_dry_run_mutates_nothing_with_exact_calls(
    bump_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-PIN-DRY-RUN-OUTPUT: dry-run writes files or alters the exact stdout."""
    registry, ci, before_registry, before_ci = _snapshot(bump_tree)
    latest, peel = _stale_spies()
    assert _bump(latest=latest, peel=peel, dry_run=True) == []
    assert registry.read_text(encoding="utf-8") == before_registry
    assert ci.read_text(encoding="utf-8") == before_ci
    assert capsys.readouterr().out == (f"owner/stale: v1.0.0@{_SHA_A} -> v1.1.0@{_NEW_SHA}\n")
    _assert_stale_bump_calls(latest, peel)


def test_bump_never_rewrites_the_buildkit_pin(bump_tree: Path) -> None:
    """Kills mutant M-PIN-BUILDKIT-MESSAGE: buildkit stays byte-identical and is never peeled."""
    registry = bump_tree / ".github" / "versions.toml"
    before = read_file_text(registry)
    block = before.split("[buildkit]\n", 1)[1].split("\n\n", 1)[0]
    latest = _LatestSpy({"owner/stale": "1.1.0", "owner/current": "2.0.0", "moby/buildkit": "9.9.9"})
    peel = _PeelSpy({("owner/stale", "1.1.0"): _NEW_SHA})
    errors = _bump(latest=latest, peel=peel)
    assert errors == ["versions.toml:5: moby/buildkit is outdated: registry v1.0.0, latest 9.9.9"]
    assert peel.calls == [("owner/stale", "1.1.0")]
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
    assert file_bytes(ci) == (
        f"steps:{site_newline}{expected_stale}{site_newline}{site_current}{tail}".encode()
    )
    assert file_bytes(nightly) == f"steps:{site_newline}{expected_stale}{tail}".encode()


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
    assert capsys.readouterr().out == (
        f"owner/stale: v1.0.0@{_SHA_A} -> v1.1.0@{_NEW_SHA}\n"
        "pins would be current after bump: 2 dependencies\n"
    )
