"""Named product decisions, registered at import from the catalog module."""

from __future__ import annotations

from tests.workflows import _decision_catalog as catalog
from tests.workflows._decision_catalog import (
    test_codeql_uploads_findings_with_the_narrow_write_scope,
    test_issue_edits_tag_with_the_narrow_write_scope,
    test_nightly_runs_the_full_marker_set,
    test_packaging_cannot_publish,
    test_publish_authenticates_with_trusted_publishing_and_no_token,
    test_release_please_is_owner_dispatched,
    test_scorecard_runs_on_a_schedule_and_writes_findings,
    test_the_backfill_attests_what_the_release_already_carries,
    test_the_coverage_job_does_not_rerun_pytest,
    test_the_manifest_guard_keeps_drift_as_the_git_diff_verdict,
    test_the_mutation_probe_is_bounded_and_floor_gated,
    test_the_post_release_verifier_holds_read_scopes_only,
    test_the_rehearsal_workflow_has_no_write_scope,
    test_the_roster_resolver_exposes_its_three_outputs,
)

__all__ = [
    "test_codeql_uploads_findings_with_the_narrow_write_scope",
    "test_every_catalog_decision_is_collected",
    "test_issue_edits_tag_with_the_narrow_write_scope",
    "test_nightly_runs_the_full_marker_set",
    "test_packaging_cannot_publish",
    "test_publish_authenticates_with_trusted_publishing_and_no_token",
    "test_release_please_is_owner_dispatched",
    "test_scorecard_runs_on_a_schedule_and_writes_findings",
    "test_the_backfill_attests_what_the_release_already_carries",
    "test_the_coverage_job_does_not_rerun_pytest",
    "test_the_manifest_guard_keeps_drift_as_the_git_diff_verdict",
    "test_the_mutation_probe_is_bounded_and_floor_gated",
    "test_the_post_release_verifier_holds_read_scopes_only",
    "test_the_rehearsal_workflow_has_no_write_scope",
    "test_the_roster_resolver_exposes_its_three_outputs",
]


def test_every_catalog_decision_is_collected() -> None:
    """Kills a mutant that registers a decision and never re-exports it, leaving its body dead."""
    defined = {name for name in dir(catalog) if name.startswith("test_") and callable(getattr(catalog, name))}
    collected = {name for name, value in globals().items() if name.startswith("test_")}
    missing = defined - collected
    assert not missing, f"decision bodies the roster never collects: {sorted(missing)}"
