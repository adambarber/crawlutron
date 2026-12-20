"""Coverage-job rules: the CI coverage job reports and enforces both floors."""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from pathlib import Path

from tests._ci_contract import COVERAGE_FLOOR_DOORS
from tests.workflows._model import Job, Workflow
from tests.workflows._policy import Finding, RuleId


def _is_coverage(workflow: Workflow, job: Job) -> bool:
    return workflow.stem == "ci" and job.key == "coverage"


def _is_coverage_uploader(workflow: Workflow, job: Job) -> bool:
    return workflow.stem == "ci" and job.key in {"battery", "real-pbkdf2", "test-browser"}


def ci_coverage_needs(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if not _is_coverage(workflow, job):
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
    if not _is_coverage(workflow, job):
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
    if not _is_coverage(workflow, job):
        return
    declared = [
        str(step.with_.get("name") or step.with_.get("pattern") or "")
        for step in job.steps
        if step.uses and "download-artifact" in step.uses
    ]
    for required in (
        "coverage-data-battery-*",
        "junit-results-*",
        "coverage-data-real-pbkdf2",
        "coverage-data-test-browser",
    ):
        if required not in declared:
            yield Finding(
                RuleId.CI_COVERAGE_DOWNLOAD_ARTIFACTS.value,
                workflow.stem,
                job.key,
                job.line,
                f"{workflow.path}:{job.line}: coverage must download {required} artifact",
            )


def ci_coverage_upload_hidden(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if not _is_coverage_uploader(workflow, job):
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
    if not _is_coverage_uploader(workflow, job):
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
    if not _is_coverage(workflow, job):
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
    if not _is_coverage(workflow, job):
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
    if not _is_coverage(workflow, job):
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
        return
    if str(artifacts[0].if_ or "") != "${{ !cancelled() }}":
        yield Finding(
            RuleId.CI_COVERAGE_SINGLE_ARTIFACT.value,
            workflow.stem,
            job.key,
            artifacts[0].line,
            f"{workflow.path}:{artifacts[0].line}: the coverage report artifact upload must run on "
            "!cancelled(), not always()",
        )
    upload = artifacts[0]
    name = str(upload.with_.get("name", ""))
    if name != "coverage-report" or not str(upload.with_.get("path", "")).startswith("coverage_reports/"):
        yield Finding(
            RuleId.CI_COVERAGE_SINGLE_ARTIFACT.value,
            workflow.stem,
            job.key,
            upload.line,
            f"{workflow.path}:{upload.line}: the coverage report artifact must be named "
            "coverage-report and upload coverage_reports/",
        )


def _argv(run: str) -> list[str]:
    """One run script as argv tokens, with shell comments dropped."""
    return shlex.split(run, comments=True)


def _is_python(token: str) -> bool:
    """A python interpreter token, however the workflow spells its path."""
    return Path(token).name.startswith("python")


def _module_sites(argv: list[str], module: str) -> list[int]:
    """Token indices of real `python -m <module>` invocations in one argv."""
    return [
        index
        for index in range(1, len(argv) - 1)
        if argv[index] == "-m" and argv[index + 1] == module and _is_python(argv[index - 1])
    ]


_OPERATOR_PREFIXES = ("|", "&", ";")


def _keeps_exit_code(tail: list[str]) -> bool:
    """The door's exit code survives unless a help flag or shell operator follows it.

    `&&` is accepted (it preserves the code), a leading `!` is refused in _door_sites,
    and anything before the door (a `set +e` continuation) is still missed.
    """
    if "--help" in tail:
        return False
    return not any(token != "&&" and token.startswith(_OPERATOR_PREFIXES) for token in tail)


def _is_negated(argv: list[str], index: int) -> bool:
    """True when a shell `!` before the interpreter inverts the door's exit code."""
    return "!" in argv[:index]


def _gate_modules(argv: list[str]) -> set[str]:
    """Every `python -m scripts.coverage_*_gate` named in one argv.

    The `_gate` suffix is the family marker: a coverage report is not a door.
    """
    return {
        argv[index + 1]
        for index in range(1, len(argv) - 1)
        if argv[index] == "-m"
        and argv[index + 1].startswith("scripts.coverage_")
        and argv[index + 1].endswith("_gate")
        and _is_python(argv[index - 1])
    }


def _positions(argvs: list[list[str]], module: str, *, word: str | None = None) -> list[tuple[int, int]]:
    """(step, token) for every module site, optionally requiring a word after it."""
    found = []
    for step_index, argv in enumerate(argvs):
        for index in _module_sites(argv, module):
            if word is None or word in argv[index:]:
                found.append((step_index, index))
    return found


def _finding(workflow: Workflow, job: Job, line: int, message: str) -> Finding:
    return Finding(
        RuleId.CI_COVERAGE_FLOORS_ENFORCED.value,
        workflow.stem,
        job.key,
        line,
        f"{workflow.path}:{line}: {message}",
    )


def _undeclared_doors(workflow: Workflow, job: Job, argvs: list[list[str]]) -> Iterator[Finding]:
    named = {module for argv in argvs for module in _gate_modules(argv)}
    for extra in sorted(named - set(COVERAGE_FLOOR_DOORS)):
        yield _finding(workflow, job, job.line, f"coverage job runs undeclared door {extra}")


_ENFORCING_IFS = ("", "${{ always() }}", "${{ !cancelled() }}", "${{ success() }}")


def _door_sites(workflow: Workflow, job: Job, argvs: list[list[str]], door: str) -> Iterator[Finding]:
    """One door's enforcing sites: a runnable step after the last combine, before the reports."""
    combine = max(_positions(argvs, "coverage", word="combine"), default=None)
    report = min(_positions(argvs, "scripts.coverage_reports"), default=None)
    sites = [
        (step_index, index)
        for step_index, argv in enumerate(argvs)
        for index in _module_sites(argv, door)
        if _keeps_exit_code(argv[index + 2 :]) and not _is_negated(argv, index)
    ]
    if not sites:
        yield _finding(workflow, job, job.line, f"coverage job does not enforce {door}")
        return
    for site in sites:
        step = job.steps[site[0]]
        if str(step.if_ or "") not in _ENFORCING_IFS:
            yield _finding(
                workflow, job, step.line, f"{door} runs in a step that may be skipped (if: {step.if_})"
            )
        if combine is None or site < combine:
            yield _finding(workflow, job, job.line, f"{door} does not run after `coverage combine`")
        if report is None or site > report:
            yield _finding(workflow, job, job.line, f"{door} does not run before the coverage reports")


def _report_keeps_running(workflow: Workflow, job: Job, argvs: list[list[str]]) -> Iterator[Finding]:
    report = min(_positions(argvs, "scripts.coverage_reports"), default=None)
    if report is None:
        return
    step = job.steps[report[0]]
    if str(step.if_ or "") not in {"${{ !cancelled() }}", "${{ always() }}"}:
        yield _finding(
            workflow,
            job,
            step.line,
            "a floor breach skips the coverage reports; give the report step !cancelled()",
        )


def _coverage_argvs(workflow: Workflow, job: Job) -> list[list[str]] | None:
    """Coverage job argv tokens per step, or None for every other job."""
    if not _is_coverage(workflow, job):
        return None
    return [_argv(str(step.run or "")) for step in job.steps]


def ci_coverage_floors_enforced(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The coverage job runs both doors after combining and before reporting."""
    argvs = _coverage_argvs(workflow, job)
    if argvs is None:
        return
    yield from _undeclared_doors(workflow, job, argvs)
    for door in COVERAGE_FLOOR_DOORS:
        yield from _door_sites(workflow, job, argvs, door)
    yield from _report_keeps_running(workflow, job, argvs)


_OWN_DIFF_MODULE = "scripts.coverage_own_diff"
_OWN_DIFF_BASE_ENV = "${{ github.event.pull_request.base.sha || github.event.before }}"
_OWN_DIFF_RUN = '.venv/bin/python -m scripts.coverage_own_diff --base "$BASE_SHA"'


def _own_diff_finding(workflow: Workflow, job: Job, line: int, message: str) -> Finding:
    return Finding(
        RuleId.CI_COVERAGE_OWN_DIFF.value,
        workflow.stem,
        job.key,
        line,
        f"{workflow.path}:{line}: {message}",
    )


def _own_diff_order(
    workflow: Workflow, job: Job, step, site: tuple[int, int], argvs: list[list[str]]
) -> Iterator[Finding]:
    """Ordering and command-contract checks for one own-diff site."""
    combine = max(_positions(argvs, "coverage", word="combine"), default=None)
    if combine is None or site <= combine:
        yield _own_diff_finding(
            workflow, job, step.line, f"{_OWN_DIFF_MODULE} does not run after `coverage combine`"
        )
    for door in COVERAGE_FLOOR_DOORS:
        door_sites = _positions(argvs, door)
        if not door_sites or site[0] < min(item[0] for item in door_sites):
            yield _own_diff_finding(workflow, job, step.line, f"{_OWN_DIFF_MODULE} does not run after {door}")
    report = min(_positions(argvs, "scripts.coverage_reports"), default=None)
    if report is None or site[0] > report[0]:
        yield _own_diff_finding(
            workflow, job, step.line, f"{_OWN_DIFF_MODULE} does not run before the coverage reports"
        )
    if str(step.env.get("BASE_SHA", "")) != _OWN_DIFF_BASE_ENV:
        yield _own_diff_finding(
            workflow, job, step.line, f"{_OWN_DIFF_MODULE} BASE_SHA env must be {_OWN_DIFF_BASE_ENV}"
        )
    if str(step.run or "") != _OWN_DIFF_RUN:
        yield _own_diff_finding(workflow, job, step.line, f"{_OWN_DIFF_MODULE} run must be {_OWN_DIFF_RUN}")


def ci_coverage_own_diff(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The coverage job runs the own-code diff gate once with the PR base env."""
    argvs = _coverage_argvs(workflow, job)
    if argvs is None:
        return
    sites = _positions(argvs, _OWN_DIFF_MODULE)
    if len(sites) != 1:
        yield _own_diff_finding(
            workflow,
            job,
            job.line,
            f"coverage job must run {_OWN_DIFF_MODULE} exactly once, found {len(sites)}",
        )
        return
    site = sites[0]
    step = job.steps[site[0]]
    argv = argvs[site[0]]
    token = site[1]
    if not _keeps_exit_code(argv[token + 2 :]) or _is_negated(argv, token):
        yield _own_diff_finding(workflow, job, step.line, f"{_OWN_DIFF_MODULE} exit code can be swallowed")
    if str(step.if_ or "") not in _ENFORCING_IFS:
        yield _own_diff_finding(
            workflow,
            job,
            step.line,
            f"{_OWN_DIFF_MODULE} runs in a step that may be skipped (if: {step.if_})",
        )
    yield from _own_diff_order(workflow, job, step, site, argvs)


_CHECKOUT_PREFIX = "actions/checkout@"


def _zero_fetch_depth(value: object) -> bool:
    """True only for an integer 0 or the exact string 0, never a bool or another spelling."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value == 0
    return isinstance(value, str) and value == "0"


def ci_coverage_checkout_history(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The coverage checkout keeps full history for own-diff and precedes the own-diff step."""
    argvs = _coverage_argvs(workflow, job)
    if argvs is None:
        return
    checkouts = [
        (index, step)
        for index, step in enumerate(job.steps)
        if step.uses and step.uses.startswith(_CHECKOUT_PREFIX)
    ]
    if len(checkouts) != 1:
        yield Finding(
            RuleId.CI_COVERAGE_FETCH_DEPTH.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: coverage must check out exactly once with fetch-depth 0 "
            "for own-diff",
        )
        return
    index, checkout = checkouts[0]
    if not _zero_fetch_depth(checkout.with_.get("fetch-depth")):
        yield Finding(
            RuleId.CI_COVERAGE_FETCH_DEPTH.value,
            workflow.stem,
            job.key,
            checkout.line,
            f"{workflow.path}:{checkout.line}: coverage checkout fetch-depth must be 0 for own-diff",
        )
    own_diff = _positions(argvs, _OWN_DIFF_MODULE)
    if own_diff and index > min(item[0] for item in own_diff):
        yield Finding(
            RuleId.CI_COVERAGE_FETCH_DEPTH.value,
            workflow.stem,
            job.key,
            checkout.line,
            f"{workflow.path}:{checkout.line}: coverage checkout fetch-depth 0 must precede "
            f"{_OWN_DIFF_MODULE}",
        )
