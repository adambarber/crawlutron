"""Release-family checkouts follow the ref the release tag input declares."""

from __future__ import annotations

from copy import deepcopy

import pytest
import yaml

from tests._ci_contract import workflow_files
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

WORKFLOW_DIR = REPO_ROOT / ".github/workflows"
_LOCAL_WORKFLOW_PREFIXES = ("$/.github/workflows/", "./.github/workflows/")
_RELEASE_PRODUCER_MODULES = (
    "scripts.release.build_assert",
    "scripts.release.emit_roster",
    "scripts.release.image",
    "scripts.release.release_artifacts",
    "scripts.release.sbom",
)


def _all_workflow_documents() -> dict[str, dict[str, object]]:
    """Every parsed workflow document, keyed by file name."""
    documents: dict[str, dict[str, object]] = {}
    for path in workflow_files(WORKFLOW_DIR):
        document = yaml.safe_load(read_file_text(path))
        assert isinstance(document, dict), f"{path.name} is not a workflow mapping"
        documents[path.name] = document
    return documents


def _triggers(document: dict[str, object]) -> dict[str, object]:
    """The `on` block as a mapping; YAML 1.1 may spell the key boolean True."""
    triggers: object = document.get("on")
    if triggers is None:
        triggers = next((value for key, value in document.items() if str(key) == "True"), {})
    assert isinstance(triggers, dict)
    return {str(key): value for key, value in triggers.items()}


def _local_workflow_target(uses: object) -> str | None:
    """The workflow file a local `uses:` edge names, or None for an external one."""
    text = str(uses or "")
    for prefix in _LOCAL_WORKFLOW_PREFIXES:
        if text.startswith(prefix):
            return text[len(prefix) :].split("@", 1)[0]
    return None


def _job_local_calls(document: dict[str, object]) -> list[tuple[str, dict[str, object], str]]:
    """Job-level local reusable-workflow calls, as (job name, job mapping, target)."""
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    calls: list[tuple[str, dict[str, object], str]] = []
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        target = _local_workflow_target(job.get("uses"))
        if target is not None:
            calls.append((str(job_name), job, target))
    return calls


def _local_workflow_calls(document: dict[str, object]) -> list[tuple[str, str]]:
    """Every local reusable-workflow call in a document, as (job, target file)."""
    job_calls = _job_local_calls(document)
    calls = [(job_name, target) for job_name, _job, target in job_calls]
    for job_name, job, _target in job_calls:
        raw_steps = job.get("steps")
        if not isinstance(raw_steps, list):
            continue
        for step in raw_steps:
            if not isinstance(step, dict):
                continue
            step_target = _local_workflow_target(step.get("uses"))
            if step_target is not None:
                calls.append((job_name, step_target))
    return calls


def _release_family_documents(
    all_documents: dict[str, dict[str, object]] | None = None,
) -> dict[str, dict[str, object]]:
    """Workflows reachable from release.yml by following local reusable-workflow edges."""
    documents = _all_workflow_documents() if all_documents is None else all_documents
    family: dict[str, dict[str, object]] = {}
    queue = ["release.yml"]
    while queue:
        name = queue.pop(0)
        if name in family:
            continue
        assert name in documents, f"local workflow edge names missing workflow {name}"
        family[name] = documents[name]
        for _job_name, target in _local_workflow_calls(documents[name]):
            if target not in family and target not in queue:
                queue.append(target)
    return family


def _declared_inputs(document: dict[str, object]) -> list[str]:
    """Input names declared by the workflow's manual or reusable triggers."""
    declared: list[str] = []
    triggers = _triggers(document)
    for trigger in ("workflow_dispatch", "workflow_call"):
        block = triggers.get(trigger)
        if isinstance(block, dict):
            inputs = block.get("inputs") or {}
            if isinstance(inputs, dict):
                declared.extend(str(key) for key in inputs)
    return declared


def _tag_ref_expression(document: dict[str, object], name: str) -> str:
    """The checkout ref expression derived from the declared tag input name."""
    declared = _declared_inputs(document)
    tag_inputs = [item for item in declared if item == "tag"]
    assert tag_inputs, f"{name} declares no tag input: declared inputs are {declared}"
    tag_input = tag_inputs[0]
    return f"${{{{ inputs.{tag_input} || github.sha }}}}"


def _checkout_steps(job: dict[str, object]) -> list[dict[str, object]]:
    """A job's checkout steps, narrowed to mappings."""
    raw = job.get("steps")
    found: list[dict[str, object]] = []
    if isinstance(raw, list):
        for step in raw:
            if isinstance(step, dict) and str(step.get("uses") or "").startswith("actions/checkout@"):
                found.append(step)
    return found


def _checkout_refs(document: dict[str, object]) -> dict[str, list[str | None]]:
    """Every checkout step's collapsed ref, grouped by job; None where ref is absent."""
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    refs: dict[str, list[str | None]] = {}
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        job_refs: list[str | None] = []
        for step in _checkout_steps(job):
            with_ = step.get("with")
            raw = with_.get("ref") if isinstance(with_, dict) else None
            job_refs.append(" ".join(str(raw).split()) if raw else None)
        if job_refs:
            refs[str(job_name)] = job_refs
    return refs


def _runs_release_producer(run: str) -> bool:
    """True only when a run command invokes a release artifact-producing module."""
    tokens = run.split()
    return any(
        left == "-m" and right in _RELEASE_PRODUCER_MODULES
        for left, right in zip(tokens, tokens[1:], strict=False)
    )


def _producer_jobs(document: dict[str, object]) -> set[str]:
    """Jobs that invoke a release artifact producer, derived from their run steps."""
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    producers: set[str] = set()
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or ():
            if isinstance(step, dict) and _runs_release_producer(str(step.get("run") or "")):
                producers.add(str(job_name))
                break
    return producers


def _job_ref_errors(name: str, job_name: str, refs: list[str | None], expected: str) -> list[str]:
    """One job's wrong or missing checkout refs, in the failure-matrix wording."""
    errors: list[str] = []
    for ref in refs:
        if ref is None:
            errors.append(f"{name}: job {job_name} checks out with no ref (producers use {expected!r})")
        elif ref != expected:
            errors.append(f"{name}: job {job_name} uses ref {ref!r}, producers use {expected!r}")
    return errors


def _checkout_ref_errors(documents: dict[str, dict[str, object]]) -> list[str]:
    """Refusals naming every job whose checkout ref disagrees with the producers'."""
    expected = _tag_ref_expression(documents["release.yml"], "release.yml")
    producers = sorted(
        (name, job_name) for name, document in documents.items() for job_name in _producer_jobs(document)
    )
    assert producers, "no release artifact-producing job found: the derivation is vacuous"
    errors: list[str] = []
    for name, document in documents.items():
        declared = _tag_ref_expression(document, name)
        if declared != expected:
            errors.append(f"{name}: tag input yields {declared!r}, producers use {expected!r}")
    for name, job_name in producers:
        refs = _checkout_refs(documents[name]).get(job_name)
        assert refs is not None, f"{name}: producer job {job_name} has no checkout"
        errors.extend(_job_ref_errors(name, job_name, refs, expected))
    producer_keys = set(producers)
    for name, document in documents.items():
        for job_name, refs in _checkout_refs(document).items():
            if (name, job_name) not in producer_keys:
                errors.extend(_job_ref_errors(name, job_name, refs, expected))
    return errors


def _uses_tag_as_release_selector(document: dict[str, object]) -> bool:
    """True when a workflow forwards its tag input into RELEASE_TAG for the roster."""
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or ():
            if not isinstance(step, dict):
                continue
            env = step.get("env")
            if isinstance(env, dict) and "inputs.tag" in str(env.get("RELEASE_TAG") or ""):
                return True
    return False


def _family_call_errors(documents: dict[str, dict[str, object]]) -> list[str]:
    """Refusals naming family callers that omit or diverge the forwarded tag input."""
    expected = _tag_ref_expression(documents["release.yml"], "release.yml")
    errors: list[str] = []
    for name, document in documents.items():
        for job_name, job, target in _job_local_calls(document):
            if target not in documents:
                continue
            with_ = job.get("with")
            raw = with_.get("tag") if isinstance(with_, dict) else None
            if raw is None:
                errors.append(f"{name}: job {job_name} calls {target} with no tag input")
                continue
            collapsed = " ".join(str(raw).split())
            if _uses_tag_as_release_selector(documents[target]):
                continue
            if collapsed != expected:
                errors.append(
                    f"{name}: job {job_name} passes tag {collapsed!r} to {target}, expected {expected!r}"
                )
    return errors


def _mutated(documents: dict[str, dict[str, object]]) -> dict[str, dict[str, object]]:
    """A deep copy the mutant rows can edit without touching collection state."""
    return deepcopy(documents)


def _set_ref(document: dict[str, object], job_name: str, ref: str | None) -> None:
    """Set (or remove when None) the ref on every checkout in one job."""
    jobs = document["jobs"]
    assert isinstance(jobs, dict)
    job = jobs[job_name]
    assert isinstance(job, dict)
    for step in _checkout_steps(job):
        with_ = step.get("with")
        assert isinstance(with_, dict)
        if ref is None:
            with_.pop("ref", None)
        else:
            with_["ref"] = ref


def test_every_release_family_checkout_uses_the_artifact_producers_ref() -> None:
    """Every checkout in the release.yml-reachable family follows the producer ref."""
    documents = _release_family_documents()
    assert set(documents) == {"release.yml", "released.yml", "ci.yml", "packaging.yml"}
    producers = {
        (name, job_name) for name, document in documents.items() for job_name in _producer_jobs(document)
    }
    assert producers == {
        ("release.yml", "publish-build"),
        ("release.yml", "image"),
        ("release.yml", "attest-image"),
        ("release.yml", "sbom"),
        ("release.yml", "release-artifacts"),
        ("released.yml", "released"),
    }
    assert _checkout_ref_errors(documents) == []
    assert _family_call_errors(documents) == []


def test_a_planted_github_sha_on_the_image_job_reds_naming_the_job() -> None:
    """Mutant: the image job reverting to github.sha reds on the job's own name."""
    documents = _mutated(_release_family_documents())
    _set_ref(documents["release.yml"], "image", "${{ github.sha }}")
    errors = _checkout_ref_errors(documents)
    assert any(
        "release.yml: job image uses ref '${{ github.sha }}'" in error
        and "producers use '${{ inputs.tag || github.sha }}'" in error
        for error in errors
    ), errors


def test_a_diverged_sibling_checkout_is_named() -> None:
    """Mutant: one producer job diverging reds naming that job, not an anonymous set."""
    documents = _mutated(_release_family_documents())
    _set_ref(documents["release.yml"], "publish-build", "${{ github.sha }}")
    errors = _checkout_ref_errors(documents)
    assert any("job publish-build uses ref" in error for error in errors), errors


def test_a_checkout_with_no_ref_reds_with_the_missing_ref_phrase() -> None:
    """Mutant: a CI checkout losing its ref is distinct from the wrong-ref refusal."""
    documents = _mutated(_release_family_documents())
    _set_ref(documents["ci.yml"], "battery", None)
    errors = _checkout_ref_errors(documents)
    assert any("ci.yml: job battery checks out with no ref" in error for error in errors), errors
    assert not any("job battery uses ref" in error for error in errors), errors


@pytest.mark.parametrize("job_name", ["packaging-distributions", "packaging-image"])
def test_a_packaging_checkout_with_no_ref_reds_naming_its_job(job_name: str) -> None:
    """Mutant: either packaging checkout losing its ref reds naming that job."""
    documents = _mutated(_release_family_documents())
    _set_ref(documents["packaging.yml"], job_name, None)
    errors = _checkout_ref_errors(documents)
    assert any(f"packaging.yml: job {job_name} checks out with no ref" in error for error in errors), errors


def test_mutating_every_checkout_to_github_sha_still_reds_by_the_declared_tag_input() -> None:
    """Mutant: a uniform github.sha spelling is refused by the declared tag input."""
    documents = _mutated(_release_family_documents())
    for document in documents.values():
        for job_name in _checkout_refs(document):
            _set_ref(document, job_name, "${{ github.sha }}")
    errors = _checkout_ref_errors(documents)
    assert errors
    assert any("producers use '${{ inputs.tag || github.sha }}'" in error for error in errors), errors


@pytest.mark.parametrize(
    ("workflow", "job_name", "target"),
    [("release.yml", "ci", "ci.yml"), ("ci.yml", "packaging", "packaging.yml")],
)
def test_a_family_caller_passing_a_diverged_tag_reds_naming_the_job(
    workflow: str, job_name: str, target: str
) -> None:
    """Mutant: a family caller passing github.sha instead of the ref expression reds."""
    documents = _mutated(_release_family_documents())
    jobs = documents[workflow]["jobs"]
    assert isinstance(jobs, dict)
    job = jobs[job_name]
    assert isinstance(job, dict)
    with_ = job.get("with")
    assert isinstance(with_, dict)
    with_["tag"] = "${{ github.sha }}"
    errors = _family_call_errors(documents)
    assert any(
        f"{workflow}: job {job_name} passes tag '${{{{ github.sha }}}}' to {target}" in error
        and "expected '${{ inputs.tag || github.sha }}'" in error
        for error in errors
    ), errors


def test_non_family_release_checkouts_are_classified() -> None:
    """Release-adjacent workflows outside the family carry their own documented checkout contract."""
    documents = _all_workflow_documents()
    family = _release_family_documents(documents)
    refs = {name: _checkout_refs(document) for name, document in documents.items() if name not in family}
    # release-please checks out the release PR head branch to refresh its lock.
    assert refs["release-please.yml"]["release-please"] == [
        "${{ fromJSON(steps.release.outputs.pr || '{}').headBranchName }}"
    ]
    release_please = documents["release-please.yml"]
    jobs = release_please["jobs"]
    assert isinstance(jobs, dict)
    ci_job = jobs["ci"]
    assert isinstance(ci_job, dict)
    ci_with = ci_job.get("with")
    assert isinstance(ci_with, dict)
    assert " ".join(str(ci_with["tag"]).split()) == "${{ github.sha }}"
    # release-backfill reads only the scripts under test from the default branch.
    assert refs["release-backfill.yml"]["attest"] == [None]
    assert "Only the scripts under test are read" in read_file_text(WORKFLOW_DIR / "release-backfill.yml")
    # release-verify deliberately checks out the default branch, never the run's SHA.
    assert refs["release-verify.yml"]["verify"] == [None]
    assert "Verify the default branch, never the completed run's SHA" in read_file_text(
        WORKFLOW_DIR / "release-verify.yml"
    )
    # rehearsal is dispatch-only and follows its tag input on both of its checkouts.
    expected = _tag_ref_expression(documents["rehearsal.yml"], "rehearsal.yml")
    assert refs["rehearsal.yml"] == {"ci": [expected], "install-graph": [expected]}
