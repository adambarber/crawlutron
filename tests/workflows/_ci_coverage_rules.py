"""Coverage-job rules: the CI coverage job reports and enforces both floors."""

from __future__ import annotations

import shlex
from collections.abc import Iterator

from tests._ci_contract import COVERAGE_FLOOR_DOORS
from tests.workflows._model import Job, Workflow
from tests.workflows._policy import Finding, RuleId


def ci_coverage_needs(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "coverage":
        return
    needs = job.needs
    if set(needs) != {"changes", "battery", "real-pbkdf2", "test-browser"}:
        yield Finding(
            RuleId.CI_COVERAGE_NEEDS.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: coverage needs must be changes, battery, real-pbkdf2, test-browser",
        )


def ci_coverage_if_always(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "coverage":
        return
    if str(job.if_ or "") != "${{ always() }}":
        yield Finding(
            RuleId.CI_COVERAGE_IF_ALWAYS.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: coverage job must run if: always()",
        )


def ci_coverage_download_artifacts(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "coverage":
        return
    names = [
        str(step.with_.get("name", ""))
        for step in job.steps
        if step.uses and "download-artifact" in step.uses
    ]
    for required in (
        "coverage-data",
        "junit-results",
        "coverage-data-real-pbkdf2",
        "coverage-data-test-browser",
    ):
        if required not in names:
            yield Finding(
                RuleId.CI_COVERAGE_DOWNLOAD_ARTIFACTS.value,
                workflow.stem,
                job.key,
                job.line,
                f"{workflow.path}:{job.line}: coverage must download {required} artifact",
            )


def ci_coverage_upload_hidden(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key not in {"battery", "real-pbkdf2", "test-browser"}:
        return
    uploads = [step for step in job.steps if step.uses and "upload-artifact" in step.uses]
    hidden = [s for s in uploads if str(s.with_.get("path", "")) == ".coverage*"]
    if not any(str(s.with_.get("include-hidden-files")) in ("True", "true") for s in hidden):
        yield Finding(
            RuleId.CI_COVERAGE_UPLOAD_HIDDEN.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: {job.key} must upload .coverage* with include-hidden-files",
        )


def ci_coverage_junit_upload(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key not in {"battery", "real-pbkdf2", "test-browser"}:
        return
    junit = [
        step
        for step in job.steps
        if step.uses and "upload-artifact" in step.uses and "junit" in str(step.with_.get("name", "")).lower()
    ]
    if not junit:
        yield Finding(
            RuleId.CI_COVERAGE_JUNIT_UPLOAD.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: {job.key} must upload a junit artifact",
        )


def ci_coverage_distinct_junit_paths(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "coverage":
        return
    downloads = [step for step in job.steps if step.uses and "download-artifact" in step.uses]
    junit_downloads = [s for s in downloads if "junit" in str(s.with_.get("name", "")).lower()]
    paths = {str(s.with_.get("path", ".")) for s in junit_downloads}
    if len(paths) != len(junit_downloads):
        yield Finding(
            RuleId.CI_COVERAGE_DISTINCT_JUNIT_PATHS.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: coverage junit downloads must use distinct paths",
        )


def ci_coverage_uploads_coverage_xml(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "coverage":
        return
    uploads = [
        step
        for step in job.steps
        if step.uses and "codecov" in str(step.uses) and "coverage.xml" in str(step.with_.get("files", ""))
    ]
    if not uploads:
        yield Finding(
            RuleId.CI_COVERAGE_UPLOADS_COVERAGE_XML.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: coverage job must upload coverage_reports/coverage.xml to Codecov",
        )


def ci_coverage_single_artifact(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "coverage":
        return
    artifacts = [step for step in job.steps if step.uses and "upload-artifact" in step.uses]
    if len(artifacts) != 1:
        yield Finding(
            RuleId.CI_COVERAGE_SINGLE_ARTIFACT.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: coverage job must emit exactly one artifact",
        )


def _argv(run: str) -> list[str]:
    """One run script as argv tokens, with shell comments dropped."""
    return shlex.split(run, comments=True)


def _runs_module(argv: list[str], module: str) -> bool:
    """True when argv invokes `python -m <module>` as a real command."""
    return any(first == "-m" and second == module for first, second in zip(argv, argv[1:], strict=False))


def _first_index(argvs: list[list[str]], module: str, *, word: str | None = None) -> int | None:
    for index, argv in enumerate(argvs):
        if _runs_module(argv, module) and (word is None or word in argv):
            return index
    return None


def ci_coverage_floors_enforced(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The coverage job runs both doors after combining and before reporting."""
    if workflow.stem != "ci" or job.key != "coverage":
        return
    argvs = [_argv(str(step.run or "")) for step in job.steps]
    combine = _first_index(argvs, "coverage", word="combine")
    report = _first_index(argvs, "scripts.coverage_reports")
    for door in COVERAGE_FLOOR_DOORS:
        sites = [index for index, argv in enumerate(argvs) if _runs_module(argv, door)]
        if not sites:
            yield Finding(
                RuleId.CI_COVERAGE_FLOORS_ENFORCED.value,
                workflow.stem,
                job.key,
                job.line,
                f"{workflow.path}:{job.line}: coverage job does not enforce {door}",
            )
            continue
        for site in sites:
            if combine is None or site < combine:
                yield Finding(
                    RuleId.CI_COVERAGE_FLOORS_ENFORCED.value,
                    workflow.stem,
                    job.key,
                    job.line,
                    f"{workflow.path}:{job.line}: {door} does not run after `coverage combine`",
                )
            if report is not None and site > report:
                yield Finding(
                    RuleId.CI_COVERAGE_FLOORS_ENFORCED.value,
                    workflow.stem,
                    job.key,
                    job.line,
                    f"{workflow.path}:{job.line}: {door} runs after the coverage reports",
                )
