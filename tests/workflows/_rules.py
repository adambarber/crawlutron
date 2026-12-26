"""Total rules over the typed workflow model; waivers are named and ratcheted."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from tests.workflows._ci_coverage_rules import (
    ci_coverage_checkout_history,
    ci_coverage_distinct_junit_paths,
    ci_coverage_download_artifacts,
    ci_coverage_floors_enforced,
    ci_coverage_if_always,
    ci_coverage_junit_upload,
    ci_coverage_needs,
    ci_coverage_own_diff,
    ci_coverage_single_artifact,
    ci_coverage_upload_hidden,
    ci_coverage_uploads_coverage_xml,
)
from tests.workflows._ci_rules import (
    ci_actionlint_hook,
    ci_browser_browserforge_dataset,
    ci_browser_marker_selection,
    ci_bytecode_compileall,
    ci_dependency_review_checkout,
    ci_dependency_review_refs,
    ci_gate_jobs_start_from_prepare,
    ci_real_pbkdf2_door,
    ci_secret_scan_fetch_depth,
)
from tests.workflows._codeql_rules import (
    codeql_no_build_step,
    codeql_registry_pin,
    codeql_security_events_write,
    codeql_security_extended,
    codeql_single_sarif_upload,
)
from tests.workflows._model import POLICY, WORKFLOWS, Job, Step, Workflow
from tests.workflows._policy import Finding, RuleId, Scope
from tests.workflows._publish_rules import (
    publish_no_cache_restore,
    publish_trusted_only,
)
from tests.workflows._scheduled_rules import (
    nightly_artifacts as nightly_artifacts,
)
from tests.workflows._scheduled_rules import (
    nightly_coverage_reports,
    nightly_door_call,
    weekly_lowest_direct,
)
from tests.workflows._scheduled_rules import (
    weekly_artifacts as weekly_artifacts,
)
from tests.workflows._workflow_rules import (
    WORKFLOW_RULES,
)
from tests.workflows._workflow_rules import (
    ci_release_gated_on_ci as ci_release_gated_on_ci,
)


@dataclass(frozen=True)
class Rule:
    name: RuleId
    scope: Scope
    rationale: str
    check: Callable[[Workflow, Job], Iterator[Finding]]


def needs_resolve(workflow: Workflow, job: Job) -> Iterator[Finding]:
    for need in job.needs:
        if need not in workflow.jobs:
            yield Finding(
                RuleId.NEEDS_RESOLVE,
                workflow.stem,
                job.key,
                job.line,
                f"{workflow.path}:{job.line}: needs {need!r} names no job",
            )


def no_event_splicing_in_run(workflow: Workflow, job: Job) -> Iterator[Finding]:
    for step in job.steps:
        if step.event_spliced:
            yield Finding(
                RuleId.NO_EVENT_SPLICING,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: event input reaches a script without env binding",
            )


def no_bare_pytest(workflow: Workflow, job: Job) -> Iterator[Finding]:
    for step in job.steps:
        if POLICY.is_waived(workflow.stem, job.key, step.name, RuleId.NO_BARE_PYTEST):
            continue
        for invocation in step.command_facts.pytest_invocations:
            if invocation.filtered:
                continue
            if not _invocation_is_direct_pytest(invocation.text):
                continue
            yield Finding(
                RuleId.NO_BARE_PYTEST,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: a second default-suite run can drift from the battery: "
                f"{invocation.text}",
            )


def _invocation_is_direct_pytest(text: str) -> bool:
    """True when pytest is the command being run, not an argument to another tool."""
    stripped = text.strip()
    if stripped.startswith("xvfb-run -a "):
        stripped = stripped[len("xvfb-run -a ") :]
    if stripped.startswith("pytest") and (len(stripped) == 6 or stripped[6] in " \t"):
        return True
    if stripped.startswith("python -m pytest") or stripped.startswith("python3 -m pytest"):
        return True
    for prefix in (".venv/bin/python ", ".venv/bin/python3 "):
        if stripped.startswith(prefix):
            rest = stripped[len(prefix) :]
            if rest.startswith("-m pytest") and (len(rest) == 9 or rest[9] in " \t"):
                return True
    return False


def no_pip_install(workflow: Workflow, job: Job) -> Iterator[Finding]:
    for step in job.steps:
        if step.command_facts.pip_install and not POLICY.is_waived(
            workflow.stem, job.key, step.name, RuleId.NO_PIP_INSTALL
        ):
            yield Finding(
                RuleId.NO_PIP_INSTALL,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: pip re-resolves the frozen graph",
            )


def no_heredoc(workflow: Workflow, job: Job) -> Iterator[Finding]:
    for step in job.steps:
        if step.command_facts.heredoc:
            yield Finding(
                RuleId.NO_HEREDOC,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: a heredoc hides shell control flow",
            )


def unique_step_ids(workflow: Workflow, job: Job) -> Iterator[Finding]:
    ids = [step.id for step in job.steps if step.id]
    if len(ids) != len(set(ids)):
        yield Finding(
            RuleId.UNIQUE_STEP_IDS,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: duplicate step id in {job.key}",
        )


def uses_tests_door(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """Every direct-pytest job must call the shared run-tests door."""
    if not _job_directly_runs_pytest(job):
        return
    calls_door = any(step.uses and "run-tests" in str(step.uses) for step in job.steps)
    if not calls_door:
        yield Finding(
            RuleId.TESTS_USE_DOOR,
            workflow.stem,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: job runs pytest directly but does not call "
            f"the shared run-tests door",
        )


_HEX_DIGITS = frozenset("0123456789abcdef")


def is_pinned_codecov_action(uses: object) -> bool:
    """True when an action reference names the SHA-pinned Codecov action."""
    action, separator, ref = str(uses or "").partition("@")
    return (
        separator == "@"
        and action == "codecov/codecov-action"
        and len(ref) == 40
        and all(character in _HEX_DIGITS for character in ref)
    )


def _is_pinned_codecov(step: Step) -> bool:
    """True when the step uses the SHA-pinned Codecov action, the only carve-out target."""
    return is_pinned_codecov_action(step.uses)


def no_silent_uploads(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """No step may swallow evidence; only pinned Codecov with fail_ci_if_error:false is admitted.
    if-no-files-found:warn is refused everywhere, including Codecov."""
    for step in job.steps:
        if step.with_.get("fail_ci_if_error") is False and not _is_pinned_codecov(step):
            yield Finding(
                RuleId.SILENT_UPLOADS,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: {step.name or 'unnamed step'} sets fail_ci_if_error:false",
            )
        if step.with_.get("if-no-files-found") == "warn" or step.with_.get("if_no_files_found") == "warn":
            yield Finding(
                RuleId.SILENT_UPLOADS,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: {step.name or 'unnamed step'} sets if-no-files-found:warn",
            )
        if step.uses and "download-artifact" in str(step.uses):
            guard = str(step.if_) if step.if_ is not None else ""
            if "changes.outputs.browser" in guard:
                yield Finding(
                    RuleId.SILENT_UPLOADS,
                    workflow.stem,
                    job.key,
                    step.line,
                    f"{workflow.path}:{step.line}: {step.name or 'unnamed step'} gates a browser download on "
                    f"changes.outputs.browser instead of needs.test-browser.result",
                )


def _job_directly_runs_pytest(job: Job) -> bool:
    for step in job.steps:
        for invocation in step.command_facts.pytest_invocations:
            if _invocation_is_direct_pytest(invocation.text):
                return True
    return False


def door_no_if(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The run-tests door step may not carry a step-level if."""
    for step in job.steps:
        if step.uses and "run-tests" in str(step.uses):
            if step.if_ is not None:
                yield Finding(
                    RuleId.DOOR_NO_IF,
                    workflow.stem,
                    job.key,
                    step.line,
                    f"{workflow.path}:{step.line}: the run-tests door step carries "
                    f"step-level if={step.if_!r}, which could skip the refusal",
                )


JOB_RULES = (
    Rule(RuleId.NEEDS_RESOLVE, Scope.ALL, "a needs edge to a missing job never becomes green", needs_resolve),
    Rule(
        RuleId.NO_EVENT_SPLICING,
        Scope.WITH_STEPS,
        "event text must reach a script only through env",
        no_event_splicing_in_run,
    ),
    Rule(RuleId.NO_BARE_PYTEST, Scope.WITH_STEPS, "one default suite per push", no_bare_pytest),
    Rule(RuleId.TESTS_USE_DOOR, Scope.WITH_STEPS, "every pytest job calls the shared door", uses_tests_door),
    Rule(RuleId.DOOR_NO_IF, Scope.WITH_STEPS, "the door step may not carry a step-level if", door_no_if),
    Rule(RuleId.NO_PIP_INSTALL, Scope.WITH_STEPS, "the lock freezes the graph", no_pip_install),
    Rule(RuleId.NO_HEREDOC, Scope.WITH_STEPS, "a heredoc hides control flow", no_heredoc),
    Rule(RuleId.UNIQUE_STEP_IDS, Scope.WITH_STEPS, "step outputs are addressed by id", unique_step_ids),
    Rule(
        RuleId.SILENT_UPLOADS,
        Scope.WITH_STEPS,
        "no silent uploads or unguarded artifact consumers",
        no_silent_uploads,
    ),
    Rule(
        RuleId.CODEQL_SECURITY_EVENTS_WRITE,
        Scope.ALL,
        "codeql analyze job holds security-events:write",
        codeql_security_events_write,
    ),
    Rule(
        RuleId.CODEQL_REGISTRY_PIN,
        Scope.WITH_STEPS,
        "codeql init/analyze use the registry-pinned SHA",
        codeql_registry_pin,
    ),
    Rule(
        RuleId.CODEQL_SECURITY_EXTENDED,
        Scope.WITH_STEPS,
        "codeql init uses security-extended queries",
        codeql_security_extended,
    ),
    Rule(
        RuleId.CODEQL_NO_BUILD_STEP,
        Scope.WITH_STEPS,
        "codeql python job has no build step",
        codeql_no_build_step,
    ),
    Rule(
        RuleId.CODEQL_SINGLE_SARIF_UPLOAD,
        Scope.WITH_STEPS,
        "codeql analyze uploads SARIF once, no redundant upload step",
        codeql_single_sarif_upload,
    ),
    Rule(
        RuleId.NIGHTLY_DOOR_CALL,
        Scope.WITH_STEPS,
        "nightly test job calls the run-tests door",
        nightly_door_call,
    ),
    Rule(
        RuleId.NIGHTLY_COVERAGE_REPORTS,
        Scope.WITH_STEPS,
        "nightly runs scripts.coverage_reports",
        nightly_coverage_reports,
    ),
    Rule(
        RuleId.WEEKLY_LOWEST_DIRECT,
        Scope.WITH_STEPS,
        "weekly lowest-direct probe compiles and imports",
        weekly_lowest_direct,
    ),
    Rule(
        RuleId.CI_SECRET_SCAN_FETCH_DEPTH,
        Scope.WITH_STEPS,
        "ci secret-scan checks out with fetch-depth 0",
        ci_secret_scan_fetch_depth,
    ),
    Rule(
        RuleId.CI_DEPENDENCY_REVIEW_CHECKOUT,
        Scope.WITH_STEPS,
        "ci dependency-review checks out the trusted tree",
        ci_dependency_review_checkout,
    ),
    Rule(
        RuleId.CI_DEPENDENCY_REVIEW_REFS,
        Scope.WITH_STEPS,
        "ci dependency-review supplies base/head refs",
        ci_dependency_review_refs,
    ),
    Rule(
        RuleId.CI_REAL_PBKDF2_DOOR,
        Scope.WITH_STEPS,
        "ci real-pbkdf2 job calls the run-tests door with no step-level if",
        ci_real_pbkdf2_door,
    ),
    Rule(
        RuleId.CI_ACTIONLINT_HOOK,
        Scope.WITH_STEPS,
        "ci actionlint job runs the actionlint hook itself",
        ci_actionlint_hook,
    ),
    Rule(
        RuleId.CI_BROWSER_BROWSERFORGE_DATASET,
        Scope.WITH_STEPS,
        "ci test-browser job verifies the BrowserForge dataset via the door",
        ci_browser_browserforge_dataset,
    ),
    Rule(
        RuleId.CI_BROWSER_MARKER_SELECTION,
        Scope.WITH_STEPS,
        "ci test-browser job runs only the browser marker",
        ci_browser_marker_selection,
    ),
    Rule(
        RuleId.CI_BYTECODE_COMPILEALL,
        Scope.WITH_STEPS,
        "ci battery job precompiles bytecode over derived member src roots",
        ci_bytecode_compileall,
    ),
    Rule(
        RuleId.CI_COVERAGE_NEEDS,
        Scope.WITH_STEPS,
        "ci coverage job needs changes, battery, real-pbkdf2, test-browser",
        ci_coverage_needs,
    ),
    Rule(
        RuleId.CI_COVERAGE_IF_ALWAYS,
        Scope.WITH_STEPS,
        "ci coverage job runs if: always()",
        ci_coverage_if_always,
    ),
    Rule(
        RuleId.CI_COVERAGE_DOWNLOAD_ARTIFACTS,
        Scope.WITH_STEPS,
        "ci coverage job downloads all four coverage artifacts tolerantly",
        ci_coverage_download_artifacts,
    ),
    Rule(
        RuleId.CI_COVERAGE_UPLOAD_HIDDEN,
        Scope.WITH_STEPS,
        "ci battery/real-pbkdf2/test-browser upload hidden coverage data",
        ci_coverage_upload_hidden,
    ),
    Rule(
        RuleId.CI_COVERAGE_JUNIT_UPLOAD,
        Scope.WITH_STEPS,
        "ci battery/real-pbkdf2/test-browser upload junit artifacts",
        ci_coverage_junit_upload,
    ),
    Rule(
        RuleId.CI_COVERAGE_DISTINCT_JUNIT_PATHS,
        Scope.WITH_STEPS,
        "ci coverage job downloads junit artifacts to distinct paths",
        ci_coverage_distinct_junit_paths,
    ),
    Rule(
        RuleId.CI_COVERAGE_UPLOADS_COVERAGE_XML,
        Scope.WITH_STEPS,
        "ci coverage job uploads coverage_reports/coverage.xml to Codecov",
        ci_coverage_uploads_coverage_xml,
    ),
    Rule(
        RuleId.CI_COVERAGE_SINGLE_ARTIFACT,
        Scope.WITH_STEPS,
        "ci coverage job emits exactly one artifact",
        ci_coverage_single_artifact,
    ),
    Rule(
        RuleId.CI_COVERAGE_FLOORS_ENFORCED,
        Scope.WITH_STEPS,
        "ci coverage job enforces the global and per-package floors",
        ci_coverage_floors_enforced,
    ),
    Rule(
        RuleId.CI_COVERAGE_OWN_DIFF,
        Scope.WITH_STEPS,
        "ci coverage job enforces own-code diff coverage with the PR base env",
        ci_coverage_own_diff,
    ),
    Rule(
        RuleId.CI_COVERAGE_FETCH_DEPTH,
        Scope.WITH_STEPS,
        "ci coverage checkout fetches full history with fetch-depth 0 before own-diff",
        ci_coverage_checkout_history,
    ),
    Rule(
        RuleId.CI_GATE_JOBS_START_FROM_PREPARE,
        Scope.WITH_STEPS,
        "ci gate jobs start from $/.github/actions/prepare",
        ci_gate_jobs_start_from_prepare,
    ),
    Rule(
        RuleId.PUBLISH_NO_CACHE_RESTORE,
        Scope.WITH_STEPS,
        "publish doors and their builders restore no cache",
        publish_no_cache_restore,
    ),
    Rule(
        RuleId.PUBLISH_TRUSTED_ONLY,
        Scope.WITH_STEPS,
        "publish jobs authenticate with trusted publishing only",
        publish_trusted_only,
    ),
)


CASES = tuple(
    (item, job, rule)
    for item in WORKFLOWS
    for job in item.jobs.values()
    for rule in JOB_RULES
    if rule.scope.matches(job)
)
WF_CASES = tuple((item, rule) for item in WORKFLOWS for rule in WORKFLOW_RULES)
