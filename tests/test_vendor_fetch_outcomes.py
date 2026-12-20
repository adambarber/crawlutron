"""The manifest guard's three miss outcomes are three distinguishable answers.

A 404, a rate limit and a repository that ships no manifest each carry their own
kind and exit code, and drift is reported without being decided.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import scripts.upstream_pins as pins
import scripts.vendor_action_snapshots as vendor
from scripts.upstream_pins import NOT_FOUND, RATE_LIMITED, UNAVAILABLE, UpstreamError
from scripts.walk_primitives import read_file_text

_ACTION = "owner/action"
_SHA = "a" * 40
_MANIFEST = "action.yml"
_MANIFEST_JOB_TIMEOUT_MINUTES = 20
_MANIFEST_JOB_OVERHEAD_SECONDS = 120


@pytest.fixture
def surface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One pinned site over a scratch snapshot directory, with pruning stubbed out."""
    snapshot = tmp_path / "action-snapshots" / "owner" / "action" / f"@{_SHA}.json"
    monkeypatch.setattr(vendor, "pinned_sites", lambda: [(_ACTION, _SHA)])
    monkeypatch.setattr(vendor, "snapshot_path", lambda _action, _sha: snapshot)
    monkeypatch.setattr(vendor, "prune_orphan_snapshots", lambda: [])
    return snapshot


def _seed(surface: Path, inputs: dict[str, object]) -> str:
    """Write one snapshot body and return it, so a row can re-read what it seeded."""
    body = vendor._snapshot_body(_ACTION, _SHA, _MANIFEST, inputs)
    surface.parent.mkdir(parents=True, exist_ok=True)
    surface.write_text(body, encoding="utf-8")
    return body


def _raise(kind: str) -> object:
    def failing(_action: str, _sha: str) -> tuple[str, str] | None:
        raise UpstreamError(kind, "gh: the fetch produced no answer")

    return failing


@pytest.mark.parametrize(
    ("kind", "needle"),
    [
        (NOT_FOUND, f"fetch {NOT_FOUND}: {_ACTION}@{_SHA}"),
        (RATE_LIMITED, f"fetch {RATE_LIMITED}: {_ACTION}@{_SHA}"),
    ],
)
def test_a_missed_fetch_is_named_by_its_own_kind(
    surface: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    needle: str,
) -> None:
    monkeypatch.setattr(vendor, "_manifest_at", _raise(kind))
    assert vendor.main() == vendor.EXIT_FETCH_FAILED
    error = capsys.readouterr().err
    assert needle in error, error
    assert not surface.exists(), "a failed fetch rewrote the snapshot the guard compares against"


def test_a_fetch_that_says_nothing_is_named_not_defaulted(
    surface: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(vendor, "_manifest_at", lambda _action, _sha: None)
    assert vendor.main() == vendor.EXIT_MANIFEST_MISSING
    error = capsys.readouterr().err
    assert f"no-manifest: {_ACTION}@{_SHA}" in error, error
    assert not [line for line in error.splitlines() if line.startswith("fetch ")], (
        "a repository with no action manifest was reported as a failed fetch"
    )


def _stub_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every pin fetches a manifest that declares no inputs."""
    monkeypatch.setattr(vendor, "_manifest_at", lambda _action, _sha: (_MANIFEST, "inputs: {}\n"))


def test_an_unchanged_roster_with_fetchable_manifests_is_quiet(
    surface: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _seed(surface, {})
    _stub_fetch(monkeypatch)
    assert vendor.main() == vendor.EXIT_OK
    out, err = capsys.readouterr()
    assert "drifted" not in out, out
    assert err == "", err
    assert read_file_text(surface) == before, "an unchanged pin rewrote its snapshot"


def test_a_drifted_manifest_is_reported_by_pin_without_deciding_drift(
    surface: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(surface, {"old": {"description": "a retired input"}})
    _stub_fetch(monkeypatch)
    assert vendor.main() == vendor.EXIT_OK, "the fetch success must not be the drift verdict"
    out = capsys.readouterr().out
    assert f"drifted: {_ACTION}@{_SHA}" in out, out
    assert "vendored 1 snapshots" in out, out
    assert json.loads(read_file_text(surface))["inputs"] == {}


def test_a_sub_action_manifest_wins_over_the_repository_root_manifest() -> None:
    entries = [
        {"type": "blob", "path": "action.yml", "sha": "root"},
        {"type": "blob", "path": "sub/action.yaml", "sha": "sub"},
        {"type": "blob", "path": "sub/README.md", "sha": "readme"},
    ]
    assert vendor._manifest_path("owner/repo/sub", entries) == ("sub/action.yaml", "sub")
    assert vendor._manifest_path("owner/repo", entries) == ("action.yml", "root")


def test_a_tree_with_no_manifest_is_none_rather_than_a_failure() -> None:
    entries = [{"type": "blob", "path": "README.md", "sha": "readme"}]
    assert vendor._manifest_path("owner/repo", entries) is None


@pytest.mark.parametrize(
    ("stderr", "kind"),
    [
        ("gh: Not Found (HTTP 404)", NOT_FOUND),
        ("gh: API rate limit exceeded for installation (HTTP 403)", RATE_LIMITED),
        ("gh: Not logged in. Run gh auth login", UNAVAILABLE),
    ],
)
def test_gh_stderr_maps_to_three_named_kinds(stderr: str, kind: str) -> None:
    assert pins._classify(stderr) == kind


def test_a_failed_gh_call_raises_its_kind_instead_of_returning_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Completed:
        returncode = 1
        stdout = ""
        stderr = "gh: API rate limit exceeded (HTTP 403)"

    monkeypatch.setattr(pins.shutil, "which", lambda _name: "/usr/bin/gh")
    monkeypatch.setattr(pins.subprocess, "run", lambda *_args, **_kwargs: Completed)
    with pytest.raises(UpstreamError) as caught:
        pins.gh_api("repos/x/y/tags")
    assert caught.value.kind == RATE_LIMITED
    assert pins.gh_value("repos/x/y/tags") is None


def test_the_manifest_guard_timeout_covers_every_pinned_fetch() -> None:
    from scripts.pin_verify import load_registry, pinned_sites
    from tests.workflows._model import workflow

    job = workflow("weekly").jobs["manifest-drift-guard"]
    timeout_minutes = job.timeout_minutes
    assert timeout_minutes is not None
    pinned = len(dict.fromkeys(pinned_sites()))
    dependencies = len(load_registry())
    # Each pin costs two gh requests (tree, then manifest blob); each registry entry's
    # refresh costs up to three (tag ref, annotated tag peel, commit check).
    worst_case_seconds = (pinned * 2 + dependencies * 3) * pins.GH_API_TIMEOUT_SECONDS
    budget_seconds = timeout_minutes * 60
    assert worst_case_seconds + _MANIFEST_JOB_OVERHEAD_SECONDS <= budget_seconds, (
        f"{pinned} pins x 2 + {dependencies} dependencies x 3 at {pins.GH_API_TIMEOUT_SECONDS}s "
        f"= {worst_case_seconds}s worst case plus {_MANIFEST_JOB_OVERHEAD_SECONDS}s overhead "
        f"exceeds the {timeout_minutes}-minute job"
    )
    assert timeout_minutes == _MANIFEST_JOB_TIMEOUT_MINUTES, (
        f"manifest-drift-guard declares {timeout_minutes} minutes; "
        f"the {_MANIFEST_JOB_TIMEOUT_MINUTES}-minute envelope is the acceptance bound"
    )
