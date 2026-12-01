"""CI hygiene contracts: the lists CI keeps by hand are derived, and proven derived (#1279)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests import _ci_contract as contract
from tests import _release_tags
from tests._ci_contract import workflow_files
from tests._walk_primitives import read_file_text
from tests._workflow_documents import steps, triggers, workflow_document
from tests.chokepoint_paths import REPO_ROOT

CI_PATH = REPO_ROOT / ".github/workflows/ci.yml"
RELEASE_PATH = REPO_ROOT / ".github/workflows/release.yml"
RELEASED_PATH = REPO_ROOT / ".github/workflows/released.yml"

# The one door every test job runs the suite through; its history requirement is derived.
BATTERY_DOOR = "$/.github/actions/run-tests"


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


def _pytest_hooks() -> frozenset[str]:
    """The pre-commit hooks whose own entry runs pytest, derived from the config."""
    config = read_file_text(contract.CONFIG_PATH)
    return frozenset(
        hook_id for hook_id, hook in contract._hook_blocks(config) if "pytest" in str(hook.get("entry"))
    )


def _invokes_pytest_hook(script: str, hooks: frozenset[str]) -> bool:
    """Whether a `run:` script invokes a hook that runs pytest, whatever its id."""
    return any(
        re.search(rf"(?:^|[^\w-])pre-commit\s+run\s+{re.escape(hook)}(?:\s|$)", script) for hook in hooks
    )


def _runs_tests(job: object) -> bool:
    """Whether a job runs the suite: the shared door, a pytest script, or a pytest hook."""
    hooks = _pytest_hooks()
    for step in _runner_steps(job):
        if BATTERY_DOOR in str(step.get("uses") or ""):
            return True
        script = str(step.get("run") or "")
        if "pytest" in script or _invokes_pytest_hook(script, hooks):
            return True
    return False


def _history_offenders(root: Path) -> tuple[list[str], list[str]]:
    """The jobs running the door or a pytest script, and those among them checking out
    anything but full history. Both shapes read history, so both must fetch it.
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
                    f"{path.name} job {name} runs the suite but checks out nothing; "
                    "there is no history for the policy-schema gate to walk"
                )
            for step in checkouts:
                with_ = step.get("with") or {}
                assert isinstance(with_, dict)
                if with_.get("fetch-depth") != 0:
                    offenders.append(
                        f"{path.name} job {name} runs the suite but checks out "
                        f"fetch-depth={with_.get('fetch-depth')!r}; the policy-schema history gate "
                        "refuses a shallow clone rather than passing over zero commits"
                    )
    return ran, offenders


def test_a_job_that_runs_the_suite_fetches_the_history_its_gate_reads() -> None:
    """The history requirement is derived from the suite a job runs, not a job table."""
    ran, offenders = _history_offenders(REPO_ROOT / ".github/workflows")
    assert ran, f"no workflow job runs pytest or {BATTERY_DOOR}: the rule would pass vacuously"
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

RAW_PYTEST_WORKFLOW = """
name: probe
on: push
jobs:
  raw-pytest:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 1
      - run: .venv/bin/python -m pytest -q
"""

SHALLOW_NON_TEST_WORKFLOW = """
name: probe
on: push
jobs:
  shallow-lint:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 1
      - run: .venv/bin/ruff check .
"""

HOOK_ALIAS_WORKFLOW = """
name: probe
on: push
jobs:
  hook-alias:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 1
      - run: .venv/bin/pre-commit run battery --all-files
"""


def _written_workflow(root: Path, body: str) -> Path:
    """A one-file workflow directory, so a hole shape is judged by the live rule."""
    workflows = root / "workflows"
    workflows.mkdir()
    (workflows / "probe.yml").write_text(body, encoding="utf-8")
    return workflows


def test_a_door_job_with_no_checkout_is_refused_by_name(tmp_path: Path) -> None:
    """A door job that checks out nothing never fetches the history it reads."""
    _, offenders = _history_offenders(_written_workflow(tmp_path, GHOST_DOOR_WORKFLOW))
    assert offenders, "job ghost-door runs the suite with no checkout step, and was not refused"
    assert "ghost-door" in offenders[0], offenders


def test_a_job_running_pytest_itself_is_held_to_full_history(tmp_path: Path) -> None:
    """The policy-schema gate runs inside a pytest script, not only inside the door."""
    _, offenders = _history_offenders(_written_workflow(tmp_path, RAW_PYTEST_WORKFLOW))
    assert offenders, "job raw-pytest runs pytest at fetch-depth 1, and was not refused"
    assert "raw-pytest" in offenders[0], offenders


def test_a_shallow_job_that_runs_no_tests_is_left_alone(tmp_path: Path) -> None:
    """The converse is not universal: a testless job's depth is its own business."""
    _, offenders = _history_offenders(_written_workflow(tmp_path, SHALLOW_NON_TEST_WORKFLOW))
    assert not offenders


def test_a_job_reaching_the_suite_through_a_hook_is_held_to_full_history(tmp_path: Path) -> None:
    """The battery hook runs pytest, so invoking it is running the suite by another name."""
    _, offenders = _history_offenders(_written_workflow(tmp_path, HOOK_ALIAS_WORKFLOW))
    assert offenders, "job hook-alias runs the battery hook at fetch-depth 1, and was not refused"
    assert "hook-alias" in offenders[0], offenders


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
    """`--cov=crawlutron` does not narrow the surface: config `source_pkgs` still applies."""
    import coverage

    cov = coverage.Coverage(source=["crawlutron"], config_file=True)
    assert len(cov.config.source_pkgs) >= 8, cov.config.source_pkgs
    for member in ("crawlutron_cli", "crawlutron_mcp", "crawlutron_sdk", "safe_url"):
        assert member in cov.config.source_pkgs
