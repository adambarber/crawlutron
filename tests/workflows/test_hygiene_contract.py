"""CI hygiene contracts: the lists CI keeps by hand are derived, and proven derived (#1279)."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

from tests import _ci_contract as contract
from tests import _release_tags
from tests._ci_contract import workflow_files
from tests._walk_primitives import read_file_text
from tests._workflow_documents import steps, triggers, workflow_document
from tests.chokepoint_paths import REPO_ROOT
from tests.makefile._model import parse_makefile
from tests.workflows import _suite_reach as reach

CI_PATH = REPO_ROOT / ".github/workflows/ci.yml"
RELEASE_PATH = REPO_ROOT / ".github/workflows/release.yml"
RELEASED_PATH = REPO_ROOT / ".github/workflows/released.yml"

# The one door every test job runs the suite through; its history requirement is derived.
BATTERY_DOOR = reach.BATTERY_DOOR


def _document(path) -> dict[object, object]:
    loaded = workflow_document(path)
    return loaded


def _jobs(path) -> dict[str, object]:
    """One workflow's jobs mapping, narrowed once so every read below is typed."""
    jobs = _document(path).get("jobs")
    assert isinstance(jobs, dict)
    return {str(key): value for key, value in jobs.items()}


def _jobs_of(document: dict[object, object]) -> dict[str, object]:
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    return {str(key): value for key, value in jobs.items()}


def _tag_patterns() -> list[str]:
    """The release workflow's push tag patterns, narrowed from the parsed document."""
    on = triggers(_document(RELEASE_PATH))
    push = on.get("push")
    assert isinstance(push, dict)
    tags = push.get("tags")
    assert isinstance(tags, list)
    return [str(tag) for tag in tags]


def _required_steps_from(document: dict[object, object]) -> list[dict[str, object]]:
    return steps(_jobs_of(document)["required"])


def _runner_steps(job: object) -> list[dict[str, object]]:
    """A job's steps, or none when the job is a reusable-workflow call (it has no steps)."""
    assert isinstance(job, dict)
    return steps(job) if job.get("steps") is not None else []


def test_the_required_needs_are_the_job_graph_derivation() -> None:
    """A new gate job is invisible only if the aggregate is a hand-kept list."""
    text = read_file_text(CI_PATH)
    assert contract._required_needs(text) == contract.derived_required_needs(text)


def test_an_added_gate_job_reds_the_aggregate_contract() -> None:
    """Bite: a job the aggregate does not need is reported by name."""
    document = _document(CI_PATH)
    jobs = _jobs_of(document)
    jobs["a-new-gate"] = {"runs-on": "ubuntu-24.04", "timeout-minutes": "5", "steps": []}
    document["jobs"] = jobs
    mutated = yaml.safe_dump(document)
    with pytest.raises(AssertionError) as refusal:
        contract._assert_failure_propagation(mutated)
    assert "a-new-gate" in str(refusal.value)


def test_a_killed_need_reddens_distinctly_from_a_failed_one() -> None:
    """A killed need must read differently from a failed need; both red the gate.
    Regression for #1720: a timeout in prepare looked like pin drift."""
    text = read_file_text(CI_PATH)
    script = contract._required_gate_script(text)
    needs = contract._required_needs(text)

    def run_with(**outcomes: str):
        results = {job: "success" for job in needs}
        results.update(outcomes)
        return contract._run_script(contract._render_results(script, results))

    cancelled = run_with(**{"pin-freshness": "cancelled"})
    failed = run_with(**{"pin-freshness": "failure"})

    cancelled_output = cancelled.stdout + cancelled.stderr
    failed_output = failed.stdout + failed.stderr
    assert cancelled.returncode != 0, cancelled_output
    assert failed.returncode != 0, failed_output
    assert cancelled_output != failed_output, "cancelled and failure must not print the same diagnostic"
    assert "pin-freshness" in cancelled_output
    assert "did not complete" in cancelled_output
    assert "failed" in failed_output


def test_a_timeout_bounded_job_never_steps_on_cancelled() -> None:
    """A timeout-minutes job must not step on cancelled(). A job killed by
    its own timeout never reaches a later step, and cancelled() means a
    cancelled workflow run, not a job timeout (#1720).
    """
    document = _document(CI_PATH)
    jobs = _jobs_of(document)
    for name, job in jobs.items():
        if not isinstance(job, dict) or job.get("timeout-minutes") is None:
            continue
        job_steps = job.get("steps")
        if not isinstance(job_steps, list):
            continue
        for step in job_steps:
            if not isinstance(step, dict):
                continue
            guard = str(step.get("if") or "")
            normalized = guard.strip().removeprefix("${{").removesuffix("}}").strip()
            assert normalized != "cancelled()", (
                f"{CI_PATH.name} job {name} step {step.get('name')!r} gates on a "
                f"bare cancelled() under timeout-minutes; the step never runs "
                f"after a job timeout"
            )


def test_every_gate_job_in_the_aggregate_is_a_real_job() -> None:
    """The converse direction: a needs edge naming no job would never go green."""
    derived = contract.derived_required_needs(read_file_text(CI_PATH))
    assert "changes" not in derived, "the filter producer is not a gate"
    assert "required" not in derived, "the aggregate cannot need itself"
    assert "coverage" in derived and "battery" in derived


def test_the_release_tags_are_the_roster_vocabulary() -> None:
    """Both drift directions: a missing member tag, and a tag nothing publishes."""
    declared = _tag_patterns()
    assert not _release_tags.undeclared_tag_patterns(declared)
    assert not _release_tags.unexpected_tag_patterns(declared)


@pytest.mark.parametrize(
    "missing",
    ["crawlutron-admit-v*", "crawlutron-sdk-v*", "v*"],
    ids=["admit", "sdk", "root-alias"],
)
def test_a_missing_release_tag_pattern_is_named(missing: str) -> None:
    """Bite: the live list minus one pattern is refused, naming that pattern."""
    declared = [item for item in _tag_patterns() if item != missing]
    assert _release_tags.undeclared_tag_patterns(declared) == [missing]


def test_a_stale_release_tag_pattern_is_named() -> None:
    """Bite: a pattern for a package that does not exist reads green and ships nothing."""
    declared = [*_tag_patterns(), "crawlutron-ghost-v*"]
    assert _release_tags.unexpected_tag_patterns(declared) == ["crawlutron-ghost-v*"]


def _checkouts(job: object) -> list[dict[str, object]]:
    """One job's checkout steps: the only steps the history rule reads."""
    return [
        step for step in _runner_steps(job) if str(step.get("uses") or "").startswith("actions/checkout@")
    ]


def _runs_tests(job: object) -> bool:
    """Whether a job reaches pytest, by any shape `_suite_reach.steps_reach_pytest` judges."""
    return reach.steps_reach_pytest(_runner_steps(job))


def _judged_suite_runs_and_shallow_offenders(root: Path) -> tuple[list[str], list[str]]:
    """The jobs whose steps reach pytest and that check out anything but full history.

    Judged reach: the door, a pytest script, a named pre-commit-stage pytest hook, a bare
    `pre-commit run`, or a make target reaching pytest; ``RUNTIME_BACKSTOP_MODULE`` backstops.
    """
    ran: list[str] = []
    offenders: list[str] = []
    for path in workflow_files(root):
        for name, job in _jobs(path).items():
            if not _runs_tests(job):
                continue
            ran.append(f"{path.name}:{name}")
            checkouts = _checkouts(job)
            if not checkouts:
                offenders.append(
                    f"{path.name} job {name} reaches pytest but checks out nothing; "
                    "there is no history for the policy-schema gate to walk"
                )
            for step in checkouts:
                with_ = step.get("with") or {}
                assert isinstance(with_, dict)
                if with_.get("fetch-depth") != 0:
                    offenders.append(
                        f"{path.name} job {name} reaches pytest but checks out "
                        f"fetch-depth={with_.get('fetch-depth')!r}; the policy-schema history gate "
                        "refuses a shallow clone rather than passing over zero commits"
                    )
    return ran, offenders


def test_a_job_that_reaches_pytest_by_a_judged_shape_fetches_the_history_it_reads() -> None:
    """The history requirement is derived from the judged shapes, not a job table.

    The backstop outside that set is the runtime shallow-clone refusal named by
    ``reach.RUNTIME_BACKSTOP_MODULE``.
    """
    ran, offenders = _judged_suite_runs_and_shallow_offenders(REPO_ROOT / ".github/workflows")
    assert ran, f"no workflow job reaches pytest by a judged shape or {BATTERY_DOOR}: the rule is vacuous"
    assert not offenders, "\n".join(offenders)


GHOST_DOOR_WORKFLOW = """
name: probe
on: push
jobs:
  ghost-door:
    runs-on: ubuntu-24.04
    steps:
      - uses: $/.github/actions/run-tests
"""


def _probe_workflow(job_name: str, run: str) -> str:
    """A one-job probe workflow that checks out shallowly and runs ``run``."""
    return f"""
name: probe
on: push
jobs:
  {job_name}:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 1
      - run: {run}
"""


RAW_PYTEST_WORKFLOW = _probe_workflow("raw-pytest", ".venv/bin/python -m pytest -q")

SHALLOW_NON_TEST_WORKFLOW = _probe_workflow("shallow-lint", ".venv/bin/ruff check .")

HOOK_ALIAS_WORKFLOW = _probe_workflow("hook-alias", ".venv/bin/pre-commit run battery --all-files")

MAKE_TARGET_WORKFLOW = _probe_workflow("make-target", "make test")

BARE_PRECOMMIT_WORKFLOW = _probe_workflow("bare-precommit", ".venv/bin/pre-commit run --all-files")

MAKE_LINT_WORKFLOW = _probe_workflow("make-lint", "make lint")


def _written_workflow(root: Path, body: str) -> Path:
    """A one-file workflow directory, so a hole shape is judged by the live rule."""
    workflows = root / "workflows"
    workflows.mkdir()
    (workflows / "probe.yml").write_text(body, encoding="utf-8")
    return workflows


def test_a_door_job_with_no_checkout_is_refused_by_name(tmp_path: Path) -> None:
    """A door job that checks out nothing never fetches the history it reads."""
    _, offenders = _judged_suite_runs_and_shallow_offenders(_written_workflow(tmp_path, GHOST_DOOR_WORKFLOW))
    assert offenders, "job ghost-door reaches pytest with no checkout step, and was not refused"
    assert "ghost-door" in offenders[0], offenders


def test_a_job_running_pytest_itself_is_held_to_full_history(tmp_path: Path) -> None:
    """The policy-schema gate runs inside a pytest script, not only inside the door."""
    _, offenders = _judged_suite_runs_and_shallow_offenders(_written_workflow(tmp_path, RAW_PYTEST_WORKFLOW))
    assert offenders, "job raw-pytest runs pytest at fetch-depth 1, and was not refused"
    assert "raw-pytest" in offenders[0], offenders


def test_a_shallow_job_that_runs_no_tests_is_left_alone(tmp_path: Path) -> None:
    """The converse is not universal: a testless job's depth is its own business."""
    written = _written_workflow(tmp_path, SHALLOW_NON_TEST_WORKFLOW)
    _, offenders = _judged_suite_runs_and_shallow_offenders(written)
    assert not offenders


def test_a_job_reaching_the_suite_through_a_hook_is_held_to_full_history(tmp_path: Path) -> None:
    """The battery hook runs pytest, so naming it is reaching the suite by another name."""
    _, offenders = _judged_suite_runs_and_shallow_offenders(_written_workflow(tmp_path, HOOK_ALIAS_WORKFLOW))
    assert offenders, "job hook-alias names the battery hook at fetch-depth 1, and was not refused"
    assert "hook-alias" in offenders[0], offenders


def test_a_make_target_that_reaches_pytest_is_held_to_full_history(tmp_path: Path) -> None:
    """`make test` is the documented suite entry; the target is expanded through the parser."""
    _, offenders = _judged_suite_runs_and_shallow_offenders(_written_workflow(tmp_path, MAKE_TARGET_WORKFLOW))
    assert offenders, "job make-target runs `make test` at fetch-depth 1, and was not refused"
    assert "make-target" in offenders[0], offenders


def test_a_bare_precommit_run_is_held_to_full_history(tmp_path: Path) -> None:
    """`pre-commit run` with no hook id runs every pre-commit-stage hook, the battery included."""
    written = _written_workflow(tmp_path, BARE_PRECOMMIT_WORKFLOW)
    _, offenders = _judged_suite_runs_and_shallow_offenders(written)
    assert offenders, "job bare-precommit runs every hook at fetch-depth 1, and was not refused"
    assert "bare-precommit" in offenders[0], offenders


def test_a_make_target_that_reaches_no_pytest_hook_is_left_alone(tmp_path: Path) -> None:
    """The converse holds by derivation: `make lint` reaches the ruff hook, not the suite."""
    _, offenders = _judged_suite_runs_and_shallow_offenders(_written_workflow(tmp_path, MAKE_LINT_WORKFLOW))
    assert not offenders


def test_a_make_target_that_delegates_to_a_pytest_hook_is_judged(tmp_path: Path) -> None:
    """A pytest hook reached through `make` is the same suite run, not a spellable escape."""
    pytest_hooks = reach.pytest_hooks()
    assert pytest_hooks, "no hook runs pytest, so the derived reach would be vacuous"
    assert "ruff" not in pytest_hooks
    hook_id = sorted(pytest_hooks)[0]
    makefile = tmp_path / "Makefile"
    makefile.write_text(
        f"hook-target:\n\t$(PRE_COMMIT) run {hook_id} --all-files\n"
        "bare-target:\n\t$(PRE_COMMIT) run --all-files\n"
        "lint-target:\n\t$(PRE_COMMIT) run ruff\n",
        encoding="utf-8",
    )
    parsed = parse_makefile(makefile)
    assert reach.make_reaches_pytest("make hook-target", parsed) is True, (
        "a make target delegating to a pytest hook runs the suite and must be judged"
    )
    assert reach.make_reaches_pytest("make bare-target", parsed) is True, (
        "a make target running every hook reaches the pytest hooks and must be judged"
    )
    assert reach.make_reaches_pytest("make lint-target", parsed) is False


def test_a_make_target_that_delegates_to_another_target_is_judged(tmp_path: Path) -> None:
    """Make indirection is resolved by data: a target invoking a suite target is a suite run."""
    makefile = tmp_path / "Makefile"
    makefile.write_text(
        "check:\n\t$(MAKE) suite\nsuite:\n\t$(PYTHON) -m pytest -q\nstyle:\n\t$(MAKE) checks-lint\n"
        "checks-lint:\n\t$(PRE_COMMIT) run ruff\n",
        encoding="utf-8",
    )
    parsed = parse_makefile(makefile)
    assert reach.make_reaches_pytest("make check", parsed) is True, (
        "a make target that invokes a target running pytest runs the suite, and must be judged"
    )
    assert reach.make_reaches_pytest("make style", parsed) is False


def test_the_history_backstop_outside_the_judged_shapes_refuses_a_shallow_clone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A suite run this module does not judge is still caught at runtime, by name."""
    backstop = importlib.import_module(reach.RUNTIME_BACKSTOP_MODULE.removesuffix(".py").replace("/", "."))
    monkeypatch.setattr(backstop, "_git", lambda *args: "true")
    with pytest.raises(AssertionError) as refusal:
        getattr(backstop, reach.RUNTIME_BACKSTOP_TEST)()
    assert "shallow clone" in str(refusal.value), (
        f"{reach.RUNTIME_BACKSTOP_MODULE}:{reach.RUNTIME_BACKSTOP_TEST} no longer refuses a shallow clone, "
        "so a suite run outside the judged shapes would pass this gate over zero commits"
    )


def test_no_ci_job_fetches_tags() -> None:
    """ci.yml judges no tag: tags-at-HEAD belongs to released.yml, not to a CI gate."""
    for name, job in _jobs(CI_PATH).items():
        for step in _checkouts(job):
            with_ = step.get("with") or {}
            assert isinstance(with_, dict)
            assert with_.get("fetch-tags") is False, (
                f"ci.yml job {name} checks out fetch-tags={with_.get('fetch-tags')!r}; "
                "no CI gate reads a tag, and the extra refs cost every job the fetch"
            )


def test_the_battery_checkout_carries_the_history_its_gate_reads() -> None:
    """The policy-schema gate walks `git log`; a shallow clone would pass over nothing."""
    battery = steps(_jobs(CI_PATH)["battery"])
    checkouts = [step for step in battery if str(step.get("uses") or "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    with_ = checkouts[0].get("with") or {}
    assert isinstance(with_, dict)
    assert with_.get("fetch-depth") == 0
    assert with_.get("fetch-tags") is False


def test_every_artifact_upload_refuses_an_empty_surface() -> None:
    """A surface that must produce an artifact cannot warn and carry on."""
    for path in workflow_files(REPO_ROOT / ".github/workflows"):
        for job in _jobs(path).values():
            for step in _runner_steps(job):
                uses = str(step.get("uses") or "")
                if "upload-artifact" not in uses:
                    continue
                with_ = step.get("with") or {}
                assert isinstance(with_, dict)
                assert with_.get("if-no-files-found") == "error", (
                    f"{path.name}: {with_.get('name')!r} may not pass without its files"
                )


def test_the_artifact_pair_is_registry_governed_and_used() -> None:
    """The producer/consumer pair cannot half-disappear from the workflows."""
    import scripts.pin_verify as pv

    registry = pv.load_registry()
    used = {site[2] for source in pv.discover_sources() for site in pv.extract_pins(source)}
    assert not pv.verify_pairs(used)
    pairs = pv.load_pairs()
    assert "artifacts" in pairs
    assert set(pairs["artifacts"]) <= set(registry)


def test_a_half_lost_artifact_pair_is_named() -> None:
    """Bite: a consumer with no workflow site breaks the contract by name."""
    import scripts.pin_verify as pv

    used = {site[2] for source in pv.discover_sources() for site in pv.extract_pins(source)}
    without_consumer = {name for name in used if name != "actions/download-artifact"}
    errors = pv.verify_pairs(without_consumer)
    assert errors and "download-artifact" in errors[0], errors


def test_the_release_ref_expression_is_whitespace_normalized() -> None:
    """The pin compares collapsed text, so no call site has to spell the spacing."""
    roster = steps(_jobs(RELEASED_PATH)["released"])[0]
    with_ = roster.get("with") or {}
    assert isinstance(with_, dict)
    collapsed = " ".join(str(with_["ref"]).split())
    assert collapsed == "${{ inputs.tag || github.sha }}"


def test_the_coverage_door_measures_every_declared_member() -> None:
    """Mutant: a dropped migrations flag in any consumer reds this exact-set row."""
    import coverage

    from tests._coverage_contract import (
        ACTION,
        MAKEFILE,
        PYPROJECT,
        action_coverage_flags,
        derived_flags,
        derived_sources,
        documented_coverage_command,
        literal_cov_flags,
        makefile_coverage_flags,
    )

    sources = derived_sources()
    cov = coverage.Coverage(source=[sources[0]], config_file=True)
    assert len(cov.config.source_pkgs) >= 8, cov.config.source_pkgs
    assert set(cov.config.source_pkgs) <= set(sources), cov.config.source_pkgs
    for member in ("crawlutron_cli", "crawlutron_mcp", "crawlutron_sdk", "safe_url"):
        assert member in cov.config.source_pkgs
    expected = derived_flags()
    assert action_coverage_flags() == expected
    assert makefile_coverage_flags() == expected
    assert not literal_cov_flags(read_file_text(ACTION))
    assert not literal_cov_flags(read_file_text(MAKEFILE))
    pyproject_text = read_file_text(PYPROJECT)
    assert not literal_cov_flags(pyproject_text)
    assert documented_coverage_command() == (
        "python -m coverage run --branch --dynamic-context=test_function -m pytest -q "
        "$(python -m scripts.coverage_source_pkgs --cov-args)"
    )
    assert "prints every consumer's --cov flags" in pyproject_text


def test_the_coverage_docs_name_the_single_source_derivation() -> None:
    """Mutant: stale copied flags or an undocumented recipe reds this doc-sync row."""
    from tests._coverage_contract import PYPROJECT, literal_cov_flags

    contributing = read_file_text(REPO_ROOT / "CONTRIBUTING.md")
    assert "make coverage-report" in contributing
    assert "scripts/coverage_source_pkgs.py" in contributing
    governance = read_file_text(REPO_ROOT / "docs/architecture-governance.md")
    assert "scripts/coverage_source_pkgs.py" in governance
    assert "--cov-args" in governance
    assert not literal_cov_flags(read_file_text(PYPROJECT))


def test_literal_cov_flag_scanner_ignores_comments_similar_flags_and_quotes() -> None:
    """Kills mutant M-REGEX: comment text and --covariates=x are quiet; real flags are named."""
    from tests._coverage_contract import literal_cov_flags

    assert literal_cov_flags("# --cov=handcopied\n") == []
    assert literal_cov_flags("python -m pytest --covariates=x\n") == []
    assert literal_cov_flags("python -m pytest --cov=x\n") == ["--cov=x"]
    assert literal_cov_flags("python -m pytest '--cov=quoted'\n") == ["--cov=quoted"]
    assert literal_cov_flags('python -m pytest "--cov=double"\n') == ["--cov=double"]
    assert literal_cov_flags("python -m pytest --cov=\n") == []
    assert literal_cov_flags("python -m pytest --cov=x # --cov=comment\n") == ["--cov=x"]
    assert literal_cov_flags("python -m pytest \\\n  --cov=continued\n") == ["--cov=continued"]
