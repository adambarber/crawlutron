"""The `gh` door: what each run writes, what it refuses, and what it never writes on a dry run."""

from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.labels as labels_module
from scripts.labels import REMEDY_MARKER, GhError, main, run_gh
from scripts.labels_manifest import Refusal, load_config
from scripts.labels_render import render_labeler
from tests._labels_fixtures import ALIASES, Stub, manifest
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT


def test_a_dry_run_census_writes_nothing() -> None:
    """Kills a mutant that drops the dry-run branch and edits on a plan print."""
    stub = Stub(issues=[{"number": 7, "title": "chore: tidy", "body": "Kind: defect", "labels": []}])
    assert main(["--all", "--dry-run"], runner=stub) == 1
    assert stub.writes == [], "a dry run must not call issue edit or label edit"


def test_a_census_writes_the_plan_it_printed() -> None:
    """Kills a mutant that forgets `--add-label`, writing an edit with no change."""
    stub = Stub(issues=[{"number": 7, "title": "chore: tidy", "body": "Kind: defect", "labels": []}])
    assert main(["--all"], runner=stub) == 0
    edits = [argv for argv in stub.writes if argv[:2] == ["issue", "edit"]]
    assert edits == [["issue", "edit", "7", "--add-label", "kind:defect,managed:tagger"]]


def test_a_pull_request_number_is_refused_by_the_issue_mode() -> None:
    """Kills a mutant that tags a pull request, which `gh issue view` answers for."""
    pull = {
        "number": 2244,
        "title": "feat(x): a chunk",
        "body": "",
        "labels": [],
        "pull_request": {"url": "x"},
    }
    stub = Stub(issues=[pull])
    assert main(["--issue", "2244"], runner=stub) == 2
    assert stub.writes == [], "a pull request must never be labelled by the issue tagger"
    assert not [argv for argv in stub.calls if argv[:2] == ["issue", "view"]], (
        "`gh issue view --json` rejects `pull_request`, so its payload can never carry the key"
    )


def test_the_census_excludes_pull_requests() -> None:
    """Kills a mutant that tags a pull request, which the issue listing also returns."""
    issue = {"number": 7, "title": "chore: tidy", "body": "Kind: defect", "labels": []}
    pull = {
        "number": 99,
        "title": "fix(admit): a chunk",
        "body": "",
        "labels": [],
        "pull_request": {"url": "x"},
    }
    stub = Stub(pages=[[issue, pull]])
    assert main(["--all"], runner=stub) == 0
    assert [argv[2] for argv in stub.writes] == ["7"], "the PR entry never reaches an edit"


def test_one_issue_is_tagged_by_number() -> None:
    """Kills a mutant that ignores `--issue` and runs the whole census instead."""
    stub = Stub(issues=[{"number": 7, "title": "fix(admit): a chunk", "body": "", "labels": []}])
    assert main(["--issue", "7"], runner=stub) == 0
    assert ["api", "repos/{owner}/{repo}/issues/7"] in stub.calls, "the single read is the REST shape"
    assert ["issue", "edit", "7", "--add-label", "area:admission,kind:defect,managed:tagger"] in stub.calls


def test_a_canonical_issue_writes_nothing() -> None:
    """Kills a mutant that edits an issue already carrying everything it derives."""
    stub = Stub(
        issues=[
            {
                "number": 7,
                "title": "chore: tidy",
                "body": "Kind: defect",
                "labels": [{"name": "kind:defect"}, {"name": "managed:tagger"}],
            }
        ]
    )
    assert main(["--all"], runner=stub) == 0
    assert stub.writes == []


def test_an_issue_with_unknown_tokens_reports_them(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills a mutant that silently drops a token no vocabulary owns."""
    stub = Stub(issues=[{"number": 7, "title": "chore: tidy", "body": "Severity: blocker", "labels": []}])
    assert main(["--issue", "7"], runner=stub) == 0
    assert "unknown tokens: 1 distinct (severity blocker x1)" in capsys.readouterr().out


def test_a_sync_dry_run_writes_nothing() -> None:
    """Kills a mutant whose sync step ignores the dry run and creates the label."""
    stub = Stub()
    assert main(["--sync-repo", "--dry-run"], runner=stub) == 1
    assert stub.writes == [], "a dry run must not call label create, edit or delete"


def test_the_sync_creates_updates_and_deletes() -> None:
    """Kills a mutant that prints the sync plan and never writes it."""
    stub = Stub(
        labels=[
            {"name": "kind:defect", "color": "000000", "description": "a stale description"},
            {"name": "stray-label", "color": "ffffff", "description": ""},
        ]
    )
    assert main(["--sync-repo", "--yes"], runner=stub) == 1
    assert any(argv[:3] == ["label", "create", "managed:tagger"] for argv in stub.calls)
    assert ["label", "delete", "stray-label", "--yes"] in stub.calls
    assert any(argv[:2] == ["label", "edit"] and argv[2] == "kind:defect" for argv in stub.calls)


def test_a_transient_gh_failure_is_retried() -> None:
    """Kills a mutant that raises on the first secondary-rate-limit response."""
    stub = Stub(
        issues=[{"number": 7, "title": "chore: tidy", "body": "Kind: defect", "labels": []}],
        failures=["You have exceeded a secondary rate limit"],
    )
    assert main(["--issue", "7"], runner=stub) == 0
    assert len([argv for argv in stub.calls if argv[:2] == ["api", "repos/{owner}/{repo}/issues/7"]]) == 2


def test_a_refusal_failure_is_not_retried() -> None:
    """Kills a mutant that retries every failure, hiding a genuine refusal."""
    stub = Stub(failures=["issue not found"])
    assert main(["--issue", "7"], runner=stub) == 2
    assert len(stub.calls) == 1, "a refusal is reported, never retried"


def test_a_census_gives_up_after_the_retries() -> None:
    """Kills a mutant that loops forever on a rate limit, or reports it as success."""
    stub = Stub(failures=["You have exceeded a secondary rate limit"] * 3)
    assert main(["--all"], runner=stub) == 2
    assert len(stub.calls) == 3, "three attempts, then the failure is reported"


def test_a_status_code_inside_a_sentence_is_not_transient() -> None:
    """Kills a mutant matching a bare `503` in prose, retrying a refusal three times."""
    stub = Stub(failures=["could not find issue 503"])
    assert main(["--issue", "7"], runner=stub) == 2
    assert len(stub.calls) == 1, "only a status token or a known phrase is retried"


def test_a_bare_invocation_compares_the_labeler_and_writes_nothing() -> None:
    """Kills a mutant whose bare invocation falls through to a repository-wide write."""
    stub = Stub()
    assert main([], runner=stub) == 0, "the committed labeler is the manifest render"
    assert stub.calls == [], "the compare mode reads no issue and writes nothing"


def test_two_modes_are_a_usage_error() -> None:
    """Kills a mutant that silently prefers the sync when `--issue` is also given."""
    with pytest.raises(SystemExit) as caught:
        main(["--issue", "7", "--sync-repo"], runner=Stub())
    assert caught.value.code == 2


def test_a_sync_that_would_delete_refuses_without_confirmation() -> None:
    """Kills a mutant that deletes a repo label on a run nobody confirmed."""
    stub = Stub(labels=[{"name": "stray-label", "color": "ffffff", "description": ""}])
    assert main(["--sync-repo"], runner=stub) == 2
    assert stub.writes == [], "an unconfirmed sync writes nothing"


def test_the_sync_refuses_the_delete_while_a_retired_label_still_has_a_carrier(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a mutant whose sync never reads the carriers, so the zero-carrier guard is unfed."""
    carried = [{"number": 7, "labels": [{"name": "milestone:M5 Tests"}]}]
    stub = Stub(
        labels=[{"name": "milestone:M5 Tests", "color": "1D76DB", "description": ""}],
        issues=carried,
    )
    assert main(["--sync-repo", "--yes"], runner=stub) == 2
    assert "still carried by issues" in capsys.readouterr().err
    assert not [argv for argv in stub.calls if argv[:2] == ["label", "delete"]]


def test_the_sync_deletes_a_retired_label_once_no_issue_carries_it() -> None:
    """Kills a mutant that refuses every retired delete, leaving the dead family in the repo."""
    stub = Stub(labels=[{"name": "milestone:M5 Tests", "color": "1D76DB", "description": ""}])
    assert main(["--sync-repo", "--yes"], runner=stub) == 1
    assert ["label", "delete", "milestone:M5 Tests", "--yes"] in stub.calls


def test_an_issue_payload_that_is_not_an_object_is_refused() -> None:
    """Kills a mutant that reads a list as an issue and tags a number it invented."""
    stub = Stub(issues=[["not", "an", "object"]])
    assert main(["--issue", "7"], runner=stub) == 2
    assert stub.writes == []


def test_a_census_page_that_is_not_a_list_is_refused() -> None:
    """Kills a mutant trusting a payload shape it never checked."""
    assert main(["--all"], runner=Stub(pages={"not": "a list"})) == 2
    assert main(["--all"], runner=Stub(pages=[{"not": "a list"}])) == 2


def test_a_label_entry_without_a_name_is_refused() -> None:
    """Kills a mutant that keys the repo listing on a missing name."""
    assert main(["--sync-repo", "--dry-run"], runner=Stub(label_payload=[{"color": "ededed"}])) == 2


def test_a_label_listing_that_is_not_a_list_is_refused() -> None:
    """Kills a mutant that iterates a scalar listing, crashing instead of refusing."""
    assert main(["--sync-repo", "--dry-run"], runner=Stub(label_payload=5)) == 2


def test_a_label_payload_that_is_not_a_list_is_refused() -> None:
    """Kills a mutant that iterates a scalar payload, crashing instead of refusing."""
    stub = Stub(issues=[{"number": 7, "title": "chore: tidy", "body": "Kind: defect", "labels": 5}])
    assert main(["--issue", "7"], runner=stub) == 2
    assert stub.writes == []


def test_an_alias_carrier_is_migrated_on_the_live_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills a mutant that prints `-severity-minor` and never removes it."""
    monkeypatch.setattr("scripts.labels.load_config", lambda: manifest(tmp_path, aliases=ALIASES))
    stub = Stub(
        issues=[
            {
                "number": 7,
                "title": "chore: tidy",
                "body": "",
                "labels": [{"name": "severity-minor"}, {"name": "managed:tagger"}],
            }
        ]
    )
    assert main(["--all"], runner=stub) == 0
    assert [
        "issue",
        "edit",
        "7",
        "--add-label",
        "managed:tagger,severity:low",
        "--remove-label",
        "severity-minor",
    ] in stub.calls


def test_a_dry_run_census_prints_the_removal_it_would_make(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills a mutant whose printed plan omits the labels a rerun would remove."""
    monkeypatch.setattr("scripts.labels.load_config", lambda: manifest(tmp_path, aliases=ALIASES))
    stub = Stub(
        issues=[{"number": 7, "title": "chore: tidy", "body": "", "labels": [{"name": "severity-minor"}]}]
    )
    assert main(["--all", "--dry-run"], runner=stub) == 1
    assert "#7 +managed:tagger,severity:low -severity-minor" in capsys.readouterr().out
    assert stub.writes == []


def test_the_gh_door_refuses_when_gh_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant that calls a missing `gh` and reports the OS error as a verdict."""
    monkeypatch.setattr("scripts.labels.shutil.which", lambda name: None)
    with pytest.raises(Refusal, match="gh is not installed"):
        run_gh(["api", "x"])


def test_the_gh_door_reports_a_failed_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant that ignores `gh`'s exit code and parses an empty stdout."""
    monkeypatch.setattr("scripts.labels.shutil.which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(
        "scripts.labels.subprocess.run",
        lambda argv, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="boom"),
    )
    with pytest.raises(GhError, match="boom"):
        run_gh(["api", "x"])


def test_the_gh_door_returns_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant that drops `gh`'s output after a successful call."""
    monkeypatch.setattr("scripts.labels.shutil.which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(
        "scripts.labels.subprocess.run",
        lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout='{"ok": true}', stderr=""),
    )
    assert run_gh(["api", "x"]) == '{"ok": true}'


def test_the_script_runs_as_the_workflow_invokes_it() -> None:
    """Kills a mutant whose entry point only works inside pytest's import path."""
    done = subprocess.run(
        [sys.executable, "-m", "scripts.labels", "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0
    assert "usage: labels" in done.stdout


def test_the_module_entry_point_runs_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant that defines the entry point but never runs it."""
    monkeypatch.setattr(sys, "argv", ["labels", "--help"])
    module = labels_module.__file__
    assert module is not None
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(module, run_name="__main__")
    assert caught.value.code == 0


def test_the_gh_door_reports_a_timeout_as_a_retryable_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant letting `TimeoutExpired` escape as a traceback the workflow cannot retry."""
    monkeypatch.setattr("scripts.labels.shutil.which", lambda name: "/usr/bin/gh")

    def hang(argv: list[str], **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(argv[0], 120)

    monkeypatch.setattr("scripts.labels.subprocess.run", hang)
    with pytest.raises(GhError, match="timed out"):
        run_gh(["api", "x"])


def test_a_label_entry_that_is_not_named_is_refused() -> None:
    """Kills a mutant that reads a nameless label entry as a label the issue carries."""
    stub = Stub(issues=[{"number": 7, "title": "chore: tidy", "labels": [{"color": "ededed"}]}])
    assert main(["--issue", "7"], runner=stub) == 2
    assert stub.writes == []


def test_a_response_that_is_not_json_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills a mutant letting a garbled `gh` response escape as a JSON traceback."""
    assert main(["--all"], runner=lambda argv: "not json") == 2
    assert "is not JSON" in capsys.readouterr().err
    assert main(["--issue", "7"], runner=lambda argv: "not json") == 2
    assert main(["--sync-repo", "--dry-run"], runner=lambda argv: "not json") == 2


def test_a_payload_that_names_no_issue_number_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills a mutant that coerces a missing number with `int(str(None))`."""
    stub = Stub(issues=[{"title": "chore: tidy", "body": "", "labels": []}])
    assert main(["--issue", "7"], runner=stub) == 2
    assert "names no issue number" in capsys.readouterr().err
    assert stub.writes == []


def test_the_render_mode_writes_the_labeler_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant whose --render prints the render and writes nothing."""
    target = tmp_path / "labeler.yml"
    monkeypatch.setattr("scripts.labels.DOC", target)
    assert main(["--render"], runner=Stub()) == 0
    assert read_file_text(target) == render_labeler(load_config())


def test_a_settled_render_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant that rewrites the file every run, so a hook can never settle."""
    target = tmp_path / "labeler.yml"
    monkeypatch.setattr("scripts.labels.DOC", target)
    assert main(["--render"], runner=Stub()) == 0
    before = target.stat().st_mtime_ns
    assert main(["--render"], runner=Stub()) == 0
    assert target.stat().st_mtime_ns == before


def test_a_render_dry_run_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant that ignores --dry-run in the render mode."""
    target = tmp_path / "labeler.yml"
    monkeypatch.setattr("scripts.labels.DOC", target)
    assert main(["--render", "--dry-run"], runner=Stub()) == 1
    assert not target.exists()


def _remedy_issue() -> dict[str, object]:
    return {"number": 7, "title": "chore: tidy", "body": "", "labels": []}


def test_the_remedy_comment_is_created_when_absent() -> None:
    """Kills a mutant that computes the remedies and writes nothing."""
    stub = Stub(issues=[_remedy_issue()])
    assert main(["--remedy", "7"], runner=stub) == 1
    [write] = stub.rest_writes
    assert write[:4] == ["api", "-X", "POST", "repos/{owner}/{repo}/issues/7/comments"]
    assert REMEDY_MARKER in write[-1]
    assert "no severity: field" in write[-1], "the body names every missing family"


def test_a_rerun_on_an_unchanged_issue_writes_no_comment() -> None:
    """Kills a mutant that patches the comment on every event, spamming the issue."""
    stub = Stub(issues=[_remedy_issue()])
    assert main(["--remedy", "7"], runner=stub) == 1
    body = stub.rest_writes[0][-1].removeprefix("body=")
    settled = Stub(issues=[_remedy_issue()], comments=[{"id": 5, "body": body}])
    assert main(["--remedy", "7"], runner=settled) == 0
    assert settled.rest_writes == []


def test_a_changed_remedy_patches_the_one_marked_comment() -> None:
    """Kills a mutant that creates a second comment instead of updating the marked one."""
    stub = Stub(
        issues=[_remedy_issue()],
        comments=[{"id": 5, "body": f"{REMEDY_MARKER}\n\n- old remedy"}],
    )
    assert main(["--remedy", "7"], runner=stub) == 1
    [write] = stub.rest_writes
    assert write[:4] == ["api", "-X", "PATCH", "repos/{owner}/{repo}/issues/comments/5"]


def test_a_resolved_issue_deletes_the_marked_comment() -> None:
    """Kills a mutant that leaves a stale remedy on an issue that now names every field."""
    stub = Stub(
        issues=[
            {
                "number": 7,
                "title": "chore: tidy",
                "body": "kind: defect\narea: tests\nseverity: low\n",
                "labels": [],
            }
        ],
        comments=[{"id": 5, "body": f"{REMEDY_MARKER}\n\n- old remedy"}],
    )
    assert main(["--remedy", "7"], runner=stub) == 1
    assert stub.rest_writes == [["api", "-X", "DELETE", "repos/{owner}/{repo}/issues/comments/5"]]


def test_an_unmarked_comment_is_never_touched() -> None:
    """Kills a mutant that patches the first comment rather than the one it owns."""
    stub = Stub(issues=[_remedy_issue()], comments=[{"id": 5, "body": "a human wrote this"}])
    assert main(["--remedy", "7"], runner=stub) == 1
    assert all("issues/comments/5" not in argv for argv in stub.calls)


def test_a_remedy_dry_run_writes_nothing() -> None:
    """Kills a mutant that ignores --dry-run in the remedy mode."""
    stub = Stub(issues=[_remedy_issue()])
    assert main(["--remedy", "7", "--dry-run"], runner=stub) == 1
    assert stub.rest_writes == []


def test_a_remedy_on_a_pull_request_is_refused() -> None:
    """Kills a mutant that comments on a pull request, which the issue endpoint answers for."""
    pull = {"number": 9, "title": "feat(x): a chunk", "body": "", "labels": [], "pull_request": {"url": "x"}}
    stub = Stub(issues=[pull])
    assert main(["--remedy", "9"], runner=stub) == 2
    assert stub.rest_writes == []


def test_a_closed_issue_is_never_written_by_the_census() -> None:
    """Kills a mutant that backfills history, which the owner ruled out."""
    open_issue = {"number": 7, "title": "chore: tidy", "body": "Kind: defect", "labels": [], "state": "open"}
    closed = {"number": 8, "title": "chore: tidy", "body": "Kind: defect", "labels": [], "state": "closed"}
    stub = Stub(pages=[[open_issue, closed]])
    assert main(["--all"], runner=stub) == 0
    edited = [argv[2] for argv in stub.calls if argv[:2] == ["issue", "edit"]]
    assert edited == ["7"], "the closed issue is read and counted, never written"


def test_a_closed_issue_is_refused_by_the_issue_mode() -> None:
    """Kills a mutant that tags a closed issue on an explicit request."""
    closed = {"number": 8, "title": "chore: tidy", "body": "Kind: defect", "labels": [], "state": "closed"}
    stub = Stub(issues=[closed])
    assert main(["--issue", "8"], runner=stub) == 2
    assert stub.writes == []


def test_a_closed_issue_is_refused_by_the_remedy_mode() -> None:
    """Kills a mutant that comments a remedy onto a closed issue."""
    closed = {"number": 8, "title": "chore: tidy", "body": "", "labels": [], "state": "closed"}
    stub = Stub(issues=[closed])
    assert main(["--remedy", "8"], runner=stub) == 2
    assert stub.rest_writes == []


def test_a_resolved_issue_with_no_comment_writes_nothing() -> None:
    """Kills a mutant that creates an empty remedy comment on an issue that needs none."""
    stub = Stub(
        issues=[
            {
                "number": 7,
                "title": "chore: tidy",
                "body": "kind: defect\narea: tests\nseverity: low\n",
                "labels": [],
            }
        ]
    )
    assert main(["--remedy", "7"], runner=stub) == 0
    assert stub.rest_writes == []
