"""Typed rules for the nightly and weekly workflow contracts."""

from __future__ import annotations

from collections.abc import Iterator

from tests.workflows._model import Job, Workflow
from tests.workflows._policy import Finding, RuleId, workflow_finding
from tests.workflows._triggers import schedule_crons

#: The failure dump the egress topology fixture writes before it asserts (#2285).
EGRESS_DIAGNOSTICS_PATH = "tmp/egress-diagnostics"


def _artifact_upload_steps(workflow: Workflow):
    """Every upload-artifact step across the workflow's jobs."""
    for job in workflow.jobs.values():
        for step in job.steps:
            if "upload-artifact" in (step.uses or ""):
                yield step


def nightly_triggers(workflow: Workflow) -> Iterator[Finding]:
    if workflow.stem != "nightly":
        return
    on = workflow.on_
    if schedule_crons(on) != ["0 3 * * *"]:
        yield Finding(
            RuleId.NIGHTLY_TRIGGERS.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: nightly schedule must be 0 3 * * *",
        )
    if "workflow_dispatch" not in on:
        yield Finding(
            RuleId.NIGHTLY_TRIGGERS.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: nightly requires workflow_dispatch",
        )


def nightly_name(workflow: Workflow) -> Iterator[Finding]:
    if workflow.stem != "nightly":
        return
    if "nightly" not in (workflow.name or "").lower():
        yield Finding(
            RuleId.NIGHTLY_NAME.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: workflow name must contain 'nightly'",
        )


def nightly_concurrency(workflow: Workflow) -> Iterator[Finding]:
    if workflow.stem != "nightly":
        return
    concurrency = workflow.concurrency
    if concurrency is None:
        yield Finding(
            RuleId.NIGHTLY_CONCURRENCY.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: nightly must declare concurrency",
        )
        return
    if not isinstance(concurrency, dict):
        yield Finding(
            RuleId.NIGHTLY_CONCURRENCY.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: nightly concurrency must be a mapping",
        )
        return
    if "github.event_name" not in str(concurrency.get("group", "")):
        yield Finding(
            RuleId.NIGHTLY_CONCURRENCY.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: nightly concurrency group must separate the triggers by event_name",
        )
    if str(concurrency.get("cancel-in-progress", "")) != "${{ github.event_name == 'workflow_dispatch' }}":
        yield Finding(
            RuleId.NIGHTLY_CONCURRENCY.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: nightly cancel-in-progress must cancel only a superseded dispatch",
        )


def nightly_door_call(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "nightly" or job.key != "test":
        return
    if not any(step.uses and "run-tests" in step.uses for step in job.steps):
        yield Finding(
            RuleId.NIGHTLY_DOOR_CALL.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: nightly test job must call the run-tests door",
        )


def nightly_coverage_reports(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "nightly":
        return
    reports = any(step.run and "scripts.coverage_reports" in step.run for step in job.steps)
    if job.key == "coverage" and not reports:
        yield Finding(
            RuleId.NIGHTLY_COVERAGE_REPORTS.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: nightly consumer must report after combining fragments",
        )
    if job.key == "test" and reports:
        yield Finding(
            RuleId.NIGHTLY_COVERAGE_REPORTS.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: producer cannot report from the door's uncombined fragment",
        )


def nightly_artifacts(workflow: Workflow) -> Iterator[Finding]:
    if workflow.stem != "nightly":
        return
    has_coverage = False
    has_junit = False
    has_egress = False
    for step in _artifact_upload_steps(workflow):
        path = str(step.with_.get("path", ""))
        name = str(step.name or "").lower()
        if "coverage" in name or "coverage" in path:
            has_coverage = True
        if "junit" in name or "junit" in path or "xml" in path:
            has_junit = True
        if EGRESS_DIAGNOSTICS_PATH in path and "always()" in str(step.if_ or ""):
            has_egress = True
    if not has_coverage:
        yield workflow_finding(RuleId.NIGHTLY_ARTIFACTS, workflow, "nightly must upload a coverage artifact")
    if not has_junit:
        yield workflow_finding(RuleId.NIGHTLY_ARTIFACTS, workflow, "nightly must upload a junit artifact")
    if not has_egress:
        yield workflow_finding(
            RuleId.NIGHTLY_ARTIFACTS,
            workflow,
            f"nightly must upload the egress diagnostics artifact on always() ({EGRESS_DIAGNOSTICS_PATH})",
        )


def weekly_triggers(workflow: Workflow) -> Iterator[Finding]:
    if workflow.stem != "weekly":
        return
    on = workflow.on_
    if schedule_crons(on) != ["0 4 * * 0"]:
        yield Finding(
            RuleId.WEEKLY_TRIGGERS.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: weekly schedule must be 0 4 * * 0",
        )
    if "workflow_dispatch" not in on:
        yield Finding(
            RuleId.WEEKLY_TRIGGERS.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: weekly requires workflow_dispatch",
        )


def weekly_lowest_direct(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "weekly" or job.key != "lowest-direct-resolution":
        return
    has_compile = False
    has_clean_venv = False
    has_import_check = False
    for step in job.steps:
        run = step.run or ""
        name = str(step.name or "").lower()
        if "uv pip compile" in run and "--resolution lowest-direct" in run:
            has_compile = True
        if "venv" in run and any(token in name for token in ("clean", "fresh", "new")):
            has_clean_venv = True
        if "import" in run and any(token in run for token in ("crawlutron", "admission", "safe_url")):
            has_import_check = True
    if not has_compile:
        yield Finding(
            RuleId.WEEKLY_LOWEST_DIRECT.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: uv pip compile --resolution lowest-direct step required",
        )
    if not has_clean_venv:
        yield Finding(
            RuleId.WEEKLY_LOWEST_DIRECT.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: clean venv creation step required",
        )
    if not has_import_check:
        yield Finding(
            RuleId.WEEKLY_LOWEST_DIRECT.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: import every member verification step required",
        )


def weekly_artifacts(workflow: Workflow) -> Iterator[Finding]:
    if workflow.stem != "weekly":
        return
    has_resolution = False
    for step in _artifact_upload_steps(workflow):
        name = str(step.name or "").lower()
        if "resolution" in name or "lowest" in name or "probe" in name:
            has_resolution = True
    if not has_resolution:
        yield workflow_finding(
            RuleId.WEEKLY_ARTIFACTS, workflow, "weekly must upload a resolution probe artifact"
        )
