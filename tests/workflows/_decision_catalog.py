"""Decision registrations and their assertions, owned outside pytest collection."""

from __future__ import annotations

from pathlib import Path

from scripts.pin_verify import load_registry, pin_sha
from tests.workflows._door import effective_marker, marker_default, selected_rows
from tests.workflows._model import PermissionLevel, PermissionScope, workflow
from tests.workflows._registry import Decision, decision


@decision("nightly", Decision.FULL_MARKER_SET, jobs=("test",))
def test_nightly_runs_the_full_marker_set(tmp_path: Path) -> None:
    """The nightly door's marker selects browser and slow rows, not the default deselection."""
    door = next(
        step for step in workflow("nightly").jobs["test"].steps if step.uses and "run-tests" in step.uses
    )
    raw_marker = str(door.with_.get("marker", marker_default()))
    marker = effective_marker(tmp_path, raw_marker)
    assert selected_rows(tmp_path) == {"test_plain_row"}, "the probe cannot see the default deselection"
    assert {"test_browser_row", "test_slow_row"} <= selected_rows(tmp_path, marker=marker)


@decision("release", Decision.TRUSTED_AT_PUBLISH, jobs=("publish",))
@decision("ci", Decision.TRUSTED_AT_PUBLISH, jobs=("testpypi",))
def test_publish_authenticates_with_trusted_publishing_and_no_token() -> None:
    release = workflow("release")
    publish = release.jobs["publish"]
    step = publish.step_named("Publish to PyPI (trusted publishing)")
    assert "password" not in step.with_
    assert step.with_.get("attestations") is True
    assert publish.permissions.get(PermissionScope.ID_TOKEN) == PermissionLevel.WRITE
    testpypi = workflow("ci").jobs["testpypi"]
    test_step = testpypi.step_named("Publish to TestPyPI (trusted publishing)")
    assert "password" not in test_step.with_
    assert test_step.with_.get("attestations") is True
    assert testpypi.permissions.get(PermissionScope.ID_TOKEN) == PermissionLevel.WRITE
    assert release.jobs["image"].permissions.get(PermissionScope.ID_TOKEN) == PermissionLevel.WRITE
    assert release.jobs["attest-image"].permissions.get(PermissionScope.ID_TOKEN) == PermissionLevel.WRITE
    assert release.jobs["ci"].permissions.get(PermissionScope.ID_TOKEN) == PermissionLevel.WRITE
    for name, job in release.jobs.items():
        if name not in {"attest-image", "ci", "image", "publish", "release-artifacts"}:
            assert PermissionScope.ID_TOKEN not in job.permissions
    for name, job in workflow("ci").jobs.items():
        if name not in {"testpypi", "coverage"}:
            assert PermissionScope.ID_TOKEN not in job.permissions


@decision("ci", Decision.COVERAGE_NO_RERUN, jobs=("coverage",))
def test_the_coverage_job_does_not_rerun_pytest() -> None:
    job = workflow("ci").jobs["coverage"]
    assert all("pytest" not in (step.run or "") for step in job.steps)


@decision("rehearsal", Decision.NO_WRITE_SCOPES, jobs=())
def test_the_rehearsal_workflow_has_no_write_scope() -> None:
    item = workflow("rehearsal")
    assert all(level != PermissionLevel.WRITE for level in item.permissions.values())
    assert all(
        level != PermissionLevel.WRITE for job in item.jobs.values() for level in job.permissions.values()
    )


@decision("released", Decision.ROSTER_OUTPUTS, jobs=("released",))
def test_the_roster_resolver_exposes_its_three_outputs() -> None:
    called = workflow("released").on_["workflow_call"]
    assert isinstance(called, dict)
    outputs = called["outputs"]
    assert isinstance(outputs, dict)
    assert set(outputs) == {"packages", "root_version", "selected"}


@decision("packaging", Decision.REUSABLE_ONLY, jobs=())
def test_packaging_cannot_publish() -> None:
    item = workflow("packaging")
    assert set(item.on_) == {"workflow_call"}
    assert all("pypi-publish" not in (step.uses or "") for job in item.jobs.values() for step in job.steps)


@decision("release-please", Decision.DISPATCH_ONLY, jobs=())
def test_release_please_is_owner_dispatched() -> None:
    assert set(workflow("release-please").on_) == {"workflow_dispatch"}


@decision("codeql", Decision.SECURITY_EVENTS_WRITE, jobs=("analyze",))
def test_codeql_uploads_findings_with_the_narrow_write_scope() -> None:
    analyze = workflow("codeql").jobs["analyze"]
    assert analyze.permissions.get(PermissionScope.SECURITY_EVENTS) == PermissionLevel.WRITE


@decision("scorecard", Decision.SCHEDULED_ANALYSIS, jobs=("analysis",))
def test_scorecard_runs_on_a_schedule_and_writes_findings() -> None:
    item = workflow("scorecard")
    assert "schedule" in item.on_
    assert item.jobs["analysis"].permissions.get(PermissionScope.SECURITY_EVENTS) == PermissionLevel.WRITE


@decision("labels", Decision.ISSUE_TAGGING, jobs=("tag",))
def test_issue_edits_tag_with_the_narrow_write_scope() -> None:
    """An issue event tags one issue and keeps the dispatch tagger; no other scope may write.

    Kills a mutant that adds `pull-requests: write`, runs the bulk tagger on an event,
    or lets any step edit an issue's title or body - the retriggering loop.
    """
    item = workflow("labels")
    issues = item.on_["issues"]
    assert isinstance(issues, dict)
    assert set(issues["types"]) == {"opened", "edited", "reopened"}
    dispatch = item.on_["workflow_dispatch"]
    assert isinstance(dispatch, dict)
    assert list(dispatch["inputs"]) == ["issue-number"]
    assert set(item.permissions) == {PermissionScope.ISSUES, PermissionScope.CONTENTS}
    assert item.permissions.get(PermissionScope.CONTENTS) == PermissionLevel.READ
    job = item.jobs["tag"]
    registry = load_registry()
    labeler = next(step for step in job.steps if step.uses and "issue-labeler" in str(step.uses))
    assert str(labeler.uses) == f"github/issue-labeler@{pin_sha(registry['github/issue-labeler'])}"
    assert labeler.if_ == "${{ github.event_name == 'issues' && github.event.issue.state == 'open' }}", (
        "the event path is the action's, and a closed issue is never backfilled"
    )
    assert labeler.with_ == {
        "configuration-path": ".github/labeler.yml",
        "enable-versioned-regex": 0,
        "include-title": 1,
    }, "sync-labels stays at its default 0: the action never removes a hand-set label"
    provision = next(step for step in job.steps if step.uses and "setup-uv" in str(step.uses))
    assert str(provision.uses) == f"astral-sh/setup-uv@{pin_sha(registry['astral-sh/setup-uv'])}"
    tagger = job.step_named("Tag the issue")
    assert tagger.if_ == "${{ github.event_name == 'workflow_dispatch' }}", "the bulk tagger is manual"
    assert job.steps.index(provision) < job.steps.index(tagger), "uv must be installed before it is run"
    assert (tagger.run or "").strip() == (
        "uv run --no-project --python 3.12 --with pyyaml==6.0.4 python -m scripts.labels "
        '--issue "$ISSUE_NUMBER"'
    ), "the image ships no python3-yaml, so the parser is provisioned from the pin in pyproject.toml"
    remedy = job.step_named("Upsert the remedy comment")
    assert remedy.if_ == "${{ github.event_name == 'issues' && github.event.issue.state == 'open' }}"
    assert '--remedy "$ISSUE_NUMBER"' in (remedy.run or "")
    for step in job.steps:
        run = step.run or ""
        assert "--title" not in run and "--body" not in run, (
            f"{step.name or 'unnamed step'} edits an issue's title or body, retriggering this workflow"
        )


@decision("release-verify", Decision.NO_WRITE_SCOPES, jobs=("verify",))
def test_the_post_release_verifier_holds_read_scopes_only() -> None:
    """The verifier reads the index and the Actions API; it writes to neither."""
    item = workflow("release-verify")
    assert set(item.on_) == {"workflow_run"}
    scopes = [*item.permissions.values(), *item.jobs["verify"].permissions.values()]
    assert PermissionLevel.WRITE not in scopes


@decision("weekly", Decision.MUTATION_BOUNDED, jobs=("mutation-probe",))
def test_the_mutation_probe_is_bounded_and_floor_gated() -> None:
    """The job runs the probe module: a bare mutmut cannot see this layout, and a score
    below the module's pinned floor is the only way the job fails on mutation."""
    job = workflow("weekly").jobs["mutation-probe"]
    step = job.step_named("Run the bounded weekly mutation probe")
    assert (step.run or "").strip() == ".venv/bin/python -m scripts.mutation_probe"
    assert job.timeout_minutes == 30, (
        "the measured run is 110s at 13.5 mutations/s; the ceiling is its own budget"
    )
    assert all(step.continue_on_error is None for step in job.steps), "a masked probe is not a probe"
    assert all("mutmut run" not in (item.run or "") for item in job.steps), (
        "a bare mutmut run has no [tool.mutmut] section and cannot name this tree's mutants"
    )


@decision("weekly", Decision.MANIFEST_FETCH_DISTINCT, jobs=("manifest-drift-guard",))
def test_the_manifest_guard_keeps_drift_as_the_git_diff_verdict() -> None:
    """The fetch reports misses; only the snapshot diff decides drift, after the roster check."""
    job = workflow("weekly").jobs["manifest-drift-guard"]
    vendor = job.step_named("Re-fetch every pinned action manifest and vendor snapshots")
    assert "scripts.vendor_action_snapshots" in (vendor.run or "")
    assert vendor.env.get("GH_TOKEN") == "${{ github.token }}", (
        "an unauthenticated gh fetch is rate limited on a shared runner"
    )
    peel = job.step_named("Fail if a pinned tag no longer peels to its registry commit")
    assert (peel.run or "").strip() == ".venv/bin/python -m scripts.pin_verify refresh"
    assert dict(peel.env) == {"GH_TOKEN": "${{ github.token }}"}
    roster = job.step_named("Fail if a pin or its vendored snapshot is absent from the snapshot tree")
    assert "scripts.pin_verify check" in (roster.run or "")
    verdict = job.step_named("Fail if any vendored snapshot drifted from its pinned manifest")
    assert (verdict.run or "").strip() == "git diff --exit-code -- .github/action-snapshots"
    untracked = job.step_named("Fail if the vendorer left any untracked file in the snapshot tree")
    untracked_run = untracked.run or ""
    assert "git status --porcelain --untracked-files=all -- .github/action-snapshots" in untracked_run
    assert "exit 1" in untracked_run, "printing git status without failing leaves untracked drift quiet"
    order = [step.name for step in job.steps]
    assert (
        order.index(vendor.name)
        < order.index(peel.name)
        < order.index(roster.name)
        < order.index(verdict.name)
        < order.index(untracked.name)
    ), "the fetch must create missing snapshots and the peel check must precede both drift checks"
    assert all(step.continue_on_error is None for step in job.steps), "a masked guard is not a guard"


@decision("release-backfill", Decision.ATTEST_EXISTING_ASSETS, jobs=("attest",))
def test_the_backfill_attests_what_the_release_already_carries() -> None:
    """A repair path observes; it never rebuilds, so no build machinery is reachable."""
    item = workflow("release-backfill")
    assert set(item.on_) == {"workflow_dispatch"}
    job = item.jobs["attest"]
    assert job.permissions.get(PermissionScope.ID_TOKEN) == PermissionLevel.WRITE
    assert job.permissions.get(PermissionScope.ATTESTATIONS) == PermissionLevel.WRITE
    assert all("uv build" not in (step.run or "") for step in job.steps)
    assert all("twine" not in (step.run or "") for step in job.steps)
    download = job.step_named("Download the assets the release already carries")
    assert download.run is not None and download.run.startswith("gh release download")
