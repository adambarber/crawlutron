"""The remedy comment and the render write: what each mode writes, and what it leaves alone."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.labels import REMEDY_MARKER, main
from scripts.labels_manifest import load_config
from scripts.labels_render import render_labeler
from tests._labels_fixtures import Stub
from tests._walk_primitives import read_file_text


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
    assert main(["--remedy", "7"], runner=stub) == 0
    [write] = stub.rest_writes
    assert write[:4] == ["api", "-X", "POST", "repos/{owner}/{repo}/issues/7/comments"]
    assert REMEDY_MARKER in write[-1]
    assert "no severity: field" in write[-1], "the body names every missing family"


def test_an_applied_remedy_write_is_success_and_a_dry_run_plan_is_not() -> None:
    """Kills a mutant whose applied write exits 1, reddening the workflow on its own success."""
    stub = Stub(issues=[_remedy_issue()])
    assert main(["--remedy", "7"], runner=stub) == 0
    assert len(stub.rest_writes) == 1, "the applied run really wrote"
    dry = Stub(issues=[_remedy_issue()])
    assert main(["--remedy", "7", "--dry-run"], runner=dry) == 1, "a plan is drift, not success"
    assert dry.rest_writes == []


def test_a_rerun_on_an_unchanged_issue_writes_no_comment() -> None:
    """Kills a mutant that patches the comment on every event, spamming the issue."""
    stub = Stub(issues=[_remedy_issue()])
    assert main(["--remedy", "7"], runner=stub) == 0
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
    assert main(["--remedy", "7"], runner=stub) == 0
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
    assert main(["--remedy", "7"], runner=stub) == 0
    assert stub.rest_writes == [["api", "-X", "DELETE", "repos/{owner}/{repo}/issues/comments/5"]]


def test_an_unmarked_comment_is_never_touched() -> None:
    """Kills a mutant that patches the first comment rather than the one it owns."""
    stub = Stub(issues=[_remedy_issue()], comments=[{"id": 5, "body": "a human wrote this"}])
    assert main(["--remedy", "7"], runner=stub) == 0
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


def test_the_remedy_names_a_label_the_issue_already_carries() -> None:
    """Kills a mutant whose comment ignores the labels the issue carries (#733)."""
    issue = {"number": 7, "title": "chore: tidy", "body": "", "labels": [{"name": "area:release"}]}
    stub = Stub(issues=[issue])
    assert main(["--remedy", "7"], runner=stub) == 0
    [write] = stub.rest_writes
    assert "area:release" in write[-1]


def test_duplicate_marked_comments_collapse_to_the_lowest_id() -> None:
    """Kills a mutant that leaves every marked duplicate, or picks by list order."""
    stub = Stub(
        issues=[_remedy_issue()],
        comments=[
            {"id": 9, "body": f"{REMEDY_MARKER}\n\n- old"},
            {"id": 5, "body": f"{REMEDY_MARKER}\n\n- old"},
        ],
    )
    assert main(["--remedy", "7"], runner=stub) == 0
    writes = stub.rest_writes
    assert ["api", "-X", "DELETE", "repos/{owner}/{repo}/issues/comments/9"] in writes
    assert any(
        argv[:4] == ["api", "-X", "PATCH", "repos/{owner}/{repo}/issues/comments/5"] for argv in writes
    )


def test_a_duplicate_is_deleted_even_when_the_primary_is_current() -> None:
    """Kills a mutant that collapses duplicates only when it also rewrites the body."""
    stub = Stub(issues=[_remedy_issue()])
    assert main(["--remedy", "7"], runner=stub) == 0
    body = stub.rest_writes[0][-1].removeprefix("body=")
    duplicate = Stub(
        issues=[_remedy_issue()],
        comments=[{"id": 5, "body": body}, {"id": 9, "body": body}],
    )
    assert main(["--remedy", "7"], runner=duplicate) == 0
    assert duplicate.rest_writes == [["api", "-X", "DELETE", "repos/{owner}/{repo}/issues/comments/9"]]
