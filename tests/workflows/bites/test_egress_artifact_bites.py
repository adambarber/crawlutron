"""Bite rows for the nightly egress-diagnostics artifact rule (#2285)."""

from __future__ import annotations

from tests.workflows._model import workflow
from tests.workflows._rules import nightly_artifacts


def _without_egress_upload(job) -> object:
    """One job with the egress upload removed, leaving every other artifact in place."""
    kept = tuple(step for step in job.steps if "egress-diagnostics" not in str(step.with_.get("path", "")))
    return job.model_copy(update={"steps": kept})


def test_the_diagnostics_artifact_is_required_on_its_own() -> None:
    """Killer mutant: dropping only the egress upload reds this row, coverage+junit intact."""
    wf = workflow("nightly")
    jobs = {key: _without_egress_upload(job) for key, job in wf.jobs.items()}
    findings = list(nightly_artifacts(wf.model_copy(update={"jobs": jobs})))

    assert len(findings) == 1, [finding.message for finding in findings]
    assert "egress diagnostics" in findings[0].message


def test_a_diagnostics_upload_without_always_is_not_a_dump() -> None:
    """Killer mutant: accepting any diagnostics upload reds this row (green runs skip it)."""
    wf = workflow("nightly")
    jobs = {}
    for key, job in wf.jobs.items():
        steps = tuple(
            step.model_copy(update={"if_": None})
            if "egress-diagnostics" in str(step.with_.get("path", ""))
            else step
            for step in job.steps
        )
        jobs[key] = job.model_copy(update={"steps": steps})

    findings = list(nightly_artifacts(wf.model_copy(update={"jobs": jobs})))

    assert findings and "egress diagnostics artifact on always()" in findings[0].message
