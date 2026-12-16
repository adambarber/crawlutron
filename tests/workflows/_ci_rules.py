"""Typed rules for the ci.yml history/requirements contract."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from functools import wraps
from pathlib import Path

from scripts.coverage_census import COVERAGE_ARTIFACT_PREFIX
from tests._ci_contract import REPORTING_JOBS
from tests.workflows._model import WORKFLOW_DIR, Job, Step, Workflow, parse_document
from tests.workflows._policy import Finding, RuleId


def _is_ci(workflow: Workflow) -> bool:
    return workflow.stem == "ci"


def _is_ci_job(workflow: Workflow, job: Job, key: str) -> bool:
    return workflow.stem == "ci" and job.key == key


Rule = Callable[[Workflow, Job], Iterator[Finding]]


def _only_ci_job(key: str) -> Callable[[Rule], Rule]:
    """Run a job rule only for one ci job key."""

    def decorate(rule: Rule) -> Rule:
        @wraps(rule)
        def wrapped(workflow: Workflow, job: Job) -> Iterator[Finding]:
            if _is_ci_job(workflow, job, key):
                yield from rule(workflow, job)

        return wrapped

    return decorate


def _run_tests_doors(job: Job) -> list[Step]:
    """The run-tests door steps a job declares."""
    return [step for step in job.steps if step.uses and "run-tests" in str(step.uses)]


_DOOR_PREFIX = "$/"
_FPGEN_INSTALL = "ensure_fpgen_model()"

# Every test producer runs on every event, so its consumers are gated only by its result.
_CONSUMER_GUARDS = {
    "Download real-pbkdf2": "${{ always() && needs.real-pbkdf2.result != 'skipped' }}",
    "Upload real-pbkdf2": "${{ !cancelled() && needs.real-pbkdf2.result != 'skipped' }}",
    "Upload test-browser": "${{ !cancelled() && needs.test-browser.result != 'skipped' }}",
}

# Each test producer's job key and the marker its run-tests door must select.
_PRODUCER_MARKERS = {"real-pbkdf2": "real_pbkdf2", "test-browser": "browser"}

# The census door the coverage job runs, the vocabulary the step's env must read,
# and the changes-filter prefix no coverage consumer may gate on.
_CENSUS_COMMAND = ("-m", "scripts.coverage_census")
_COMBINE_COMMAND = ("coverage", "combine")
_CENSUS_INPUTS = ("needs.real-pbkdf2.result", "needs.test-browser.result")
_CHANGES_OUTPUT = "needs.changes.outputs."


def _consumer_guard(step_name: str) -> str | None:
    """The exact guard a producer consumer step carries, by step-name prefix."""
    return next((guard for prefix, guard in _CONSUMER_GUARDS.items() if step_name.startswith(prefix)), None)


def _door_action_path(uses: str) -> Path | None:
    """The composite action file a `$/.github/...` door step names, else None."""
    if not uses.startswith(_DOOR_PREFIX):
        return None
    return WORKFLOW_DIR.parent.parent / uses[len(_DOOR_PREFIX) :] / "action.yml"


def _installs_fpgen(action: Path) -> bool:
    """True when the composite action still calls ensure_fpgen_model()."""
    if not action.is_file():
        return False
    document, _ = parse_document(action)
    runs = document.get("runs", {}) if isinstance(document, Mapping) else {}
    steps = runs.get("steps", ()) if isinstance(runs, Mapping) else ()
    return any(isinstance(step, Mapping) and _FPGEN_INSTALL in str(step.get("run") or "") for step in steps)


def _checkout_steps(job: Job) -> list[Step]:
    return [step for step in job.steps if step.uses and step.uses.startswith("actions/checkout@")]


def _fetch_depth(step: Step) -> str | None:
    return str(step.with_.get("fetch-depth", ""))


def ci_secret_scan_fetch_depth(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "secret-scan":
        return
    checkouts = _checkout_steps(job)
    if len(checkouts) != 1:
        yield Finding(
            RuleId.CI_SECRET_SCAN_FETCH_DEPTH.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: secret-scan must check out once",
        )
        return
    if _fetch_depth(checkouts[0]) != "0":
        yield Finding(
            RuleId.CI_SECRET_SCAN_FETCH_DEPTH.value,
            workflow.stem,
            job.key,
            checkouts[0].line,
            f"{workflow.path}:{checkouts[0].line}: secret-scan checkout must use fetch-depth 0",
        )


def ci_dependency_review_checkout(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if not _is_ci_job(workflow, job, "dependency-review"):
        return
    checkouts = _checkout_steps(job)
    if len(checkouts) != 1:
        yield Finding(
            RuleId.CI_DEPENDENCY_REVIEW_CHECKOUT.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: dependency-review must check out once",
        )


def ci_dependency_review_refs(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if not _is_ci_job(workflow, job, "dependency-review"):
        return
    for step in job.steps:
        uses = step.uses or ""
        if "dependency-review-action@" in uses:
            base_ref = str(step.with_.get("base-ref", ""))
            head_ref = str(step.with_.get("head-ref", ""))
            if "github.event.before" not in base_ref:
                yield Finding(
                    RuleId.CI_DEPENDENCY_REVIEW_REFS.value,
                    workflow.stem,
                    job.key,
                    step.line,
                    f"{workflow.path}:{step.line}: dependency-review base-ref must cover github.event.before",
                )
            if "github.sha" not in head_ref:
                yield Finding(
                    RuleId.CI_DEPENDENCY_REVIEW_REFS.value,
                    workflow.stem,
                    job.key,
                    step.line,
                    f"{workflow.path}:{step.line}: dependency-review head-ref must cover github.sha",
                )
            return
    yield Finding(
        RuleId.CI_DEPENDENCY_REVIEW_REFS.value,
        workflow.stem,
        job.key,
        job.line,
        f"{workflow.path}:{job.line}: dependency-review step not found",
    )


def _pbkdf2_finding(workflow: Workflow, job: Job, line: int, message: str) -> Finding:
    """One finding under the real-pbkdf2 rule, prefixed with file:line."""
    return Finding(
        RuleId.CI_REAL_PBKDF2_DOOR.value,
        workflow.stem,
        job.key,
        line,
        f"{workflow.path}:{line}: {message}",
    )


def _test_producer(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """A test producer runs on every event and reaches pytest through the door once."""
    marker = _PRODUCER_MARKERS[job.key]
    if job.if_ is not None:
        yield _pbkdf2_finding(workflow, job, job.line, f"{job.key} job must not carry a job-level if")
    if "changes" in job.needs:
        yield _pbkdf2_finding(
            workflow,
            job,
            job.line,
            f"{job.key} job reads no changes output, so it must not need changes",
        )
    door_steps = [step for step in job.steps if step.uses and "run-tests" in step.uses]
    if len(door_steps) != 1:
        yield _pbkdf2_finding(
            workflow, job, job.line, f"{job.key} job must call the run-tests door exactly once"
        )
        return
    door = door_steps[0]
    if door.if_ is not None:
        yield _pbkdf2_finding(workflow, job, door.line, f"{job.key} door step must not carry a step-level if")
    if str(door.with_.get("marker", "")) != marker:
        yield _pbkdf2_finding(workflow, job, door.line, f"{job.key} door must pass marker {marker}")


def _runs(step: Step, command: tuple[str, ...]) -> bool:
    """Whether one step's shell really runs ``command`` as consecutive tokens."""
    for segment in step.command_facts.segments:
        if segment.lstrip().startswith("#"):
            continue
        tokens = segment.split()
        if any(tuple(tokens[start : start + len(command)]) == command for start in range(len(tokens))):
            return True
    return False


def _coverage_downloads(job: Job) -> list[int]:
    """Indices of the coverage-data downloads, by the artifact prefix the census reads."""
    return [
        index
        for index, step in enumerate(job.steps)
        if step.uses
        and "download-artifact" in step.uses
        and str(step.with_.get("name") or step.with_.get("pattern") or "").startswith(
            COVERAGE_ARTIFACT_PREFIX
        )
    ]


def _coverage_census(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The census runs once, after every coverage download and before the combine."""
    steps = job.steps
    positions = [index for index, step in enumerate(steps) if _runs(step, _CENSUS_COMMAND)]
    if len(positions) != 1:
        yield _pbkdf2_finding(
            workflow,
            job,
            job.line,
            f"coverage job must run scripts.coverage_census exactly once, found {len(positions)}",
        )
        return
    census = positions[0]
    step = steps[census]
    if any(index > census for index in _coverage_downloads(job)):
        yield _pbkdf2_finding(workflow, job, step.line, "the census must run after every coverage download")
    combines = [index for index, other in enumerate(steps) if _runs(other, _COMBINE_COMMAND)]
    if not combines or census > min(combines):
        yield _pbkdf2_finding(workflow, job, step.line, "the census must run before `coverage combine`")
    values = [str(value) for value in step.env.values()]
    stale = [value for value in values if _CHANGES_OUTPUT in value]
    if stale:
        yield _pbkdf2_finding(
            workflow,
            job,
            step.line,
            f"the census reads a changes filter {stale[0]!r}: it must read job results",
        )
    missing = [reference for reference in _CENSUS_INPUTS if not any(reference in value for value in values)]
    if missing:
        yield _pbkdf2_finding(workflow, job, step.line, f"the census env must read {', '.join(missing)}")


def _coverage_data_consumers(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """Every coverage consumer reads the data its producer measured, never a changes filter."""
    for step in job.steps:
        guard = str(step.if_ or "")
        if "needs.changes.outputs." in guard:
            yield _pbkdf2_finding(
                workflow,
                job,
                step.line,
                f"coverage step {step.name!r} gates measured data on a changes filter; "
                "every producing job runs on every event",
            )
        expected = _consumer_guard(str(step.name or ""))
        if expected is not None and guard != expected:
            yield _pbkdf2_finding(
                workflow,
                job,
                step.line,
                f"coverage step {step.name!r} must carry exactly if: {expected!r} "
                "so the measured data is never dropped",
            )
    yield from _coverage_census(workflow, job)


def ci_real_pbkdf2_door(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if not _is_ci(workflow):
        return
    if job.key in _PRODUCER_MARKERS:
        yield from _test_producer(workflow, job)
    if job.key == "coverage":
        yield from _coverage_data_consumers(workflow, job)


def ci_actionlint_hook(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "actionlint":
        return
    if not any(
        step.run and ".venv/bin/pre-commit run actionlint --all-files" in step.run for step in job.steps
    ):
        yield Finding(
            RuleId.CI_ACTIONLINT_HOOK.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: actionlint job must run the actionlint hook itself",
        )


@_only_ci_job("test-browser")
def ci_browser_fpgen_model(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The run-tests door installs the pinned fpgen model before a browser run."""
    doors = _run_tests_doors(job)
    if len(doors) != 1:
        return
    door = doors[0]
    action = _door_action_path(str(door.uses))
    if action is None:
        yield Finding(
            RuleId.CI_BROWSER_FPGEN_MODEL.value,
            workflow.stem,
            job.key,
            door.line,
            f"{workflow.path}:{door.line}: test-browser door must be the local composite action",
        )
        return
    if not _installs_fpgen(action):
        yield Finding(
            RuleId.CI_BROWSER_FPGEN_MODEL.value,
            workflow.stem,
            job.key,
            job.line,
            f"{action.parent.name}/{action.name}: the run-tests door never installs the pinned fpgen model",
        )


@_only_ci_job("test-browser")
def ci_browser_marker_selection(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The browser job selects ONLY `browser`, on every trigger."""
    doors = _run_tests_doors(job)
    if len(doors) != 1:
        yield Finding(
            RuleId.CI_BROWSER_MARKER_SELECTION.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: test-browser must call the run-tests door exactly once, "
            f"found {len(doors)}",
        )
        return
    door = doors[0]
    marker = str(door.with_.get("marker", ""))
    if marker != "browser":
        yield Finding(
            RuleId.CI_BROWSER_MARKER_SELECTION.value,
            workflow.stem,
            job.key,
            door.line,
            f"{workflow.path}:{door.line}: test-browser door must pass marker 'browser', "
            f"found {marker!r}: a wider expression re-runs the fast suite",
        )
    if str(door.with_.get("browser", "")).lower() != "true":
        yield Finding(
            RuleId.CI_BROWSER_MARKER_SELECTION.value,
            workflow.stem,
            job.key,
            door.line,
            f"{workflow.path}:{door.line}: test-browser door must pass browser: true",
        )


def ci_bytecode_compileall(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if workflow.stem != "ci" or job.key != "battery":
        return
    runs = " ".join(str(step.run or "") for step in job.steps)
    if "compileall" not in runs:
        yield Finding(
            RuleId.CI_BYTECODE_COMPILEALL.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: battery job must precompile bytecode with compileall",
        )
        return
    if "packages/*/src" not in runs:
        yield Finding(
            RuleId.CI_BYTECODE_COMPILEALL.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: compileall must derive scope from member src roots",
        )
    if "tests" not in runs or "scripts" not in runs:
        yield Finding(
            RuleId.CI_BYTECODE_COMPILEALL.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: compileall must cover tests and scripts",
        )


def ci_packaging_read_only(workflow: Workflow) -> Iterator[Finding]:
    if workflow.stem != "packaging":
        return
    if dict(workflow.permissions) != {"contents": "read"}:
        yield Finding(
            RuleId.CI_PACKAGING_READ_ONLY.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: packaging workflow must declare only contents: read",
        )
    for job in workflow.jobs.values():
        for step in job.steps:
            uses = str(step.uses or "")
            run = str(step.run or "")
            for banned in ("pypi-publish", "twine upload", "docker push", "push: true"):
                if banned in uses or banned in run:
                    yield Finding(
                        RuleId.CI_PACKAGING_READ_ONLY.value,
                        workflow.stem,
                        job.key,
                        step.line,
                        f"{workflow.path}:{step.line}: packaging workflow must not publish ({banned!r})",
                    )


def ci_gate_jobs_start_from_prepare(workflow: Workflow, job: Job) -> Iterator[Finding]:
    if not _is_ci(workflow):
        return
    if job.key in {"audit", "secret-scan", "dependency-review"}:
        return
    if job.key not in REPORTING_JOBS:
        return
    uses_prepare = any(
        step.uses and str(step.uses).startswith("$/.github/actions/prepare") for step in job.steps
    )
    if not uses_prepare:
        yield Finding(
            RuleId.CI_GATE_JOBS_START_FROM_PREPARE.value,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: gate job must start from $/.github/actions/prepare",
        )


def ci_security_permissions(workflow: Workflow) -> Iterator[Finding]:
    if not _is_ci(workflow):
        return
    if dict(workflow.permissions) != {"contents": "read", "pull-requests": "read"}:
        yield Finding(
            RuleId.CI_SECURITY_PERMISSIONS.value,
            workflow.stem,
            "",
            1,
            f"{workflow.path}: CI must declare exactly contents:read and pull-requests:read",
        )


def ci_release_gated_on_ci(workflow: Workflow) -> Iterator[Finding]:
    """Every release job but the read-only roster must depend on ci transitively."""
    if workflow.stem != "release":
        return
    jobs = workflow.jobs
    gated = {"ci"} if "ci" in jobs else set()
    changed = True
    while changed:
        changed = False
        for name, job in jobs.items():
            if name not in gated and set(job.needs) & gated:
                gated.add(name)
                changed = True
    for name, job in jobs.items():
        if name not in gated and name != "released":
            yield Finding(
                RuleId.CI_RELEASE_GATED_ON_CI.value,
                workflow.stem,
                name,
                job.line,
                f"{workflow.path}:{job.line}: {name} is not downstream of the ci gate",
            )
