"""The roster derives from the manifests, and "released" from the tags at HEAD."""

from __future__ import annotations

import tomllib
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from scripts.release._common import released, roster, selected_component
from tests import _release_tags
from tests._ci_contract import SERVICE_ROOT
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._scratch_repo import stand_up, tag, write

RELEASE_WORKFLOW_PATH = REPO_ROOT / ".github/workflows/release.yml"
RELEASED_WORKFLOW_PATH = REPO_ROOT / ".github/workflows/released.yml"
CI_WORKFLOW_PATH = REPO_ROOT / ".github/workflows/ci.yml"
REHEARSAL_WORKFLOW_PATH = REPO_ROOT / ".github/workflows/rehearsal.yml"
_PRODUCER_MARKERS = (
    "actions/upload-artifact@",
    "scripts.release.emit_roster",
    "scripts.release.image",
    "scripts.release.release_artifacts",
    "scripts.release.sbom",
)


def _release_family_documents() -> dict[str, dict[str, object]]:
    """The parsed workflow documents in the release family, keyed by file name."""
    paths = {
        "release.yml": RELEASE_WORKFLOW_PATH,
        "released.yml": RELEASED_WORKFLOW_PATH,
        "ci.yml": CI_WORKFLOW_PATH,
        "rehearsal.yml": REHEARSAL_WORKFLOW_PATH,
    }
    lit: dict[str, dict[str, object]] = {}
    for name, path in paths.items():
        document = yaml.safe_load(read_file_text(path))
        assert isinstance(document, dict), f"{name} is not a workflow mapping"
        lit[name] = document
    return lit


def _tag_ref_expression(document: dict[str, object], name: str) -> str:
    """The checkout ref expression a document's declared tag input requires."""
    # YAML 1.1 parses the bare `on` key as boolean True, so accept either spelling.
    triggers: object = document.get("on")
    if triggers is None:
        triggers = next((value for key, value in document.items() if str(key) == "True"), {})
    assert isinstance(triggers, dict)
    declared: list[str] = []
    for trigger in ("workflow_dispatch", "workflow_call"):
        block = triggers.get(trigger)
        if isinstance(block, dict):
            inputs = block.get("inputs") or {}
            if isinstance(inputs, dict):
                declared.extend(str(key) for key in inputs)
    assert "tag" in declared, f"{name} declares no tag input: declared inputs are {declared}"
    return "${{ inputs.tag || github.sha }}"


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


def _producer_jobs(document: dict[str, object]) -> set[str]:
    """Jobs that emit a release artifact or the roster selecting it, derived from steps."""
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    producers: set[str] = set()
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or ():
            if not isinstance(step, dict):
                continue
            uses = str(step.get("uses") or "")
            run = str(step.get("run") or "")
            if any(marker in uses or marker in run for marker in _PRODUCER_MARKERS):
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
    assert producers, "no artifact-producing job found: the producer derivation is vacuous"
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


def test_the_roster_derives_name_version_and_path_from_each_manifest(tmp_path: Path) -> None:
    root = stand_up(tmp_path)
    entries = {entry["name"]: entry for entry in roster(root)}
    assert set(entries) == {"crawlutron", "one"}
    assert entries["one"]["version"] == "2.0.0"
    assert entries["one"]["path"] == "packages/one"
    assert entries["one"]["tag"] == "one-v2.0.0"
    assert entries["crawlutron"]["path"] == "."


def test_only_packages_whose_version_tag_points_at_head_are_released(tmp_path: Path) -> None:
    """A release-please tag names the exact version, so a stale tag releases nothing."""
    root = stand_up(tmp_path)
    tag(root, "one-v2.0.0")
    tag(root, "crawlutron-v9.9.9")
    assert [entry["name"] for entry in released(root)] == ["one"]


def test_a_bumped_version_without_its_tag_releases_nothing(tmp_path: Path) -> None:
    """The tag and the declared version must agree; a bump alone is not a release."""
    root = stand_up(tmp_path)
    tag(root, "one-v2.0.0")
    text = (root / "packages/one/pyproject.toml").read_text(encoding="utf-8")
    write(root / "packages/one/pyproject.toml", text.replace("2.0.0", "2.1.0"))
    assert tomllib.loads(text)["project"]["version"] == "2.0.0"
    assert released(root) == []


def test_tag_queries_ignore_inherited_git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hook's GIT_DIR must not redirect a fixture's tag query to the host repo."""
    root = stand_up(tmp_path)
    tag(root, "one-v2.0.0")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "absent.git"))
    assert [entry["name"] for entry in released(root)] == ["one"]


def test_selected_component_returns_the_single_released_entry(tmp_path: Path) -> None:
    """When exactly one component is tagged at HEAD, selected_component returns it."""
    root = stand_up(tmp_path)
    tag(root, "one-v2.0.0")
    entries = released(root)
    assert selected_component(entries) == entries[0]


def test_selected_component_returns_none_when_multiple_released(tmp_path: Path) -> None:
    """When multiple components are tagged at HEAD and no tag is given, fail closed (None)."""
    root = stand_up(tmp_path)
    tag(root, "one-v2.0.0")
    tag(root, "crawlutron-v1.0.0")
    entries = released(root)
    assert selected_component(entries) is None


def test_selected_component_returns_the_tagged_entry(tmp_path: Path) -> None:
    """An explicit tag selects exactly its entry from a multi-entry roster."""
    root = stand_up(tmp_path)
    tag(root, "one-v2.0.0")
    tag(root, "crawlutron-v1.0.0")
    entries = released(root)
    assert selected_component(entries, "one-v2.0.0") == entries[1]


def test_selected_component_returns_none_for_untagged(tmp_path: Path) -> None:
    """A tag naming no released entry fails closed (None)."""
    root = stand_up(tmp_path)
    tag(root, "one-v2.0.0")
    entries = released(root)
    assert selected_component(entries, "crawlutron-v1.0.0") is None


def _release_concurrency() -> dict[str, object]:
    """The release workflow's concurrency block, as a string-keyed mapping."""
    document = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    block = document["concurrency"]
    assert isinstance(block, dict)
    return {str(key): value for key, value in block.items()}


def test_component_tag_runs_serialize_per_tag_never_per_commit() -> None:
    """GitHub cancels superseded *pending* runs even with cancel-in-progress false.

    A sha-keyed group cancelled nine of eleven component tags, so the group must key on
    the tag itself: one release per tag, queued rather than superseded.
    """
    concurrency = _release_concurrency()
    assert concurrency["group"] == "release-${{ inputs.tag || github.ref_name }}"
    assert concurrency["cancel-in-progress"] is False


def test_the_concurrency_group_never_keys_on_the_commit_sha() -> None:
    """Kills the mutant that restores `release-${{ github.sha }}` (nine cancelled runs)."""
    group = str(_release_concurrency()["group"])
    assert "github.sha" not in group


def test_the_concurrency_group_falls_back_from_the_dispatch_input_to_the_tag_ref() -> None:
    """Kills the mutant `release-${{ inputs.tag }}`: empty on push, so it groups nothing.

    The fallback must be the tag ref; the sha is the wrong key and the wrong fallback.
    """
    group = " ".join(str(_release_concurrency()["group"]).split())
    assert "inputs.tag" in group
    assert group.endswith("|| github.ref_name }}"), group


def test_a_queued_release_is_never_cancelled_by_a_superseding_tag_run() -> None:
    """Kills the mutant that flips cancel-in-progress to true (pending runs die)."""
    assert _release_concurrency()["cancel-in-progress"] is False


def test_per_component_selection_runs_the_gates_and_publishes() -> None:
    """Each tag event selects exactly one component; only it runs the gates and publishes."""
    document = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    jobs = document["jobs"]
    assert jobs["released"].get("needs") in (None, [])
    called = yaml.safe_load(RELEASED_WORKFLOW_PATH.read_text(encoding="utf-8"))
    triggers = called.get("on", called.get(True))
    assert "selected" in triggers["workflow_call"]["outputs"]
    assert "needs.released.outputs.selected != '[]'" in jobs["ci"]["if"]
    for name in (
        "publish-build",
        "publish",
        "install-graph",
        "image",
        "sbom",
        "release-artifacts",
    ):
        assert "needs.released.outputs.selected != '[]'" in jobs[name]["if"], name
    # Publish side-effect jobs matrix over the selected single component, not the full set
    for name in ("publish-build", "publish", "install-graph", "sbom", "release-artifacts"):
        matrix = jobs[name]["strategy"]["matrix"]
        rendered = " ".join(str(value) for value in matrix.values())
        assert "fromJSON(needs.released.outputs.selected)" in rendered, name
        assert "fromJSON(needs.released.outputs.packages)" not in rendered, name
    # validate-all keeps validating the full released set before any upload
    validate_steps = jobs["validate-all"]["steps"]
    validate_step = next(s for s in validate_steps if "env" in s and "PACKAGES" in s.get("env", {}))
    assert validate_step["env"]["PACKAGES"] == "${{ needs.released.outputs.packages }}"


def test_a_manual_retry_can_publish_an_existing_tag_from_the_fixed_workflow() -> None:
    """Dispatch takes a tag; the checkout follows it, so old tags need no moving."""
    workflow_doc = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    dispatch_triggers = workflow_doc.get("on", workflow_doc.get(True))
    tag_input = dispatch_triggers["workflow_dispatch"]["inputs"]["tag"]
    assert tag_input["type"] == "string"
    # The image job now calls the script; verify the smoke logic travels with it
    # (the smoke family lives in image_smoke.py, split out of image.py).
    image_script = (SERVICE_ROOT / "scripts" / "release" / "image_smoke.py").read_text()
    assert "range(60)" in image_script
    assert '"curl"' in image_script
    assert '"--noproxy"' in image_script
    assert "version('crawlutron')" in image_script
    assert '"docker"' in image_script and '"inspect"' in image_script
    released_job = workflow_doc["jobs"]["released"]
    assert released_job["uses"] == "$/.github/workflows/released.yml"
    called = yaml.safe_load(RELEASED_WORKFLOW_PATH.read_text(encoding="utf-8"))
    roster_step = called["jobs"]["released"]["steps"][0]
    assert " ".join(str(roster_step["with"]["ref"]).split()) == "${{ inputs.tag || github.sha }}"


def test_every_release_family_checkout_uses_the_artifact_producers_ref() -> None:
    """Every release-family checkout follows the ref derived from artifact-producing jobs."""
    documents = _release_family_documents()
    producers = {
        (name, job_name) for name, document in documents.items() for job_name in _producer_jobs(document)
    }
    assert ("release.yml", "publish-build") in producers, producers
    assert ("release.yml", "image") in producers, producers
    assert ("released.yml", "released") in producers, producers
    assert _checkout_ref_errors(documents) == []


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


def test_mutating_every_checkout_to_github_sha_still_reds_by_the_declared_tag_input() -> None:
    """Mutant: a uniform github.sha spelling is refused by the declared tag input."""
    documents = _mutated(_release_family_documents())
    for document in documents.values():
        for job_name in _checkout_refs(document):
            _set_ref(document, job_name, "${{ github.sha }}")
    errors = _checkout_ref_errors(documents)
    assert errors
    assert any("producers use '${{ inputs.tag || github.sha }}'" in error for error in errors), errors


def test_the_release_trigger_is_the_roster_tag_vocabulary() -> None:
    """The trigger patterns ARE the roster's: both drift directions fail by name.

    Eight patterns were hand-typed and had already drifted (`crawlutron-admit` had no
    pattern to fire its release), so the vocabulary derives from each manifest's name.
    """
    document = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    triggers = document.get("on", document.get(True))
    declared = triggers["push"]["tags"]
    assert not _release_tags.undeclared_tag_patterns(declared), (
        f"release.yml does not fire on every roster tag: {_release_tags.undeclared_tag_patterns(declared)}"
    )
    assert not _release_tags.unexpected_tag_patterns(declared), (
        f"release.yml fires on tags no roster entry publishes: "
        f"{_release_tags.unexpected_tag_patterns(declared)}"
    )


def test_the_release_trigger_names_no_bare_dash_vee_wildcard() -> None:
    """A wildcard around `-v` would fire on unrelated tags; each pattern is a full name."""
    document = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    triggers = document.get("on", document.get(True))
    for pattern in triggers["push"]["tags"]:
        assert pattern == "v*" or pattern.endswith("-v*"), pattern
        assert pattern.count("*") == 1, pattern


def test_an_explicit_tag_resolves_the_roster_without_moving_the_checkout(tmp_path: Path) -> None:
    """A dispatch at main can publish a tag that points at an older commit."""
    root = stand_up(tmp_path)
    assert [entry["name"] for entry in released(root, tag="one-v2.0.0")] == ["one"]


def test_the_root_declares_every_workspace_member_as_a_runtime_dependency() -> None:
    """An omitted member makes the published app unimportable."""
    manifest_path = REPO_ROOT / "pyproject.toml"
    manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    declared = {
        str(dependency).split("[")[0].split(">=")[0].split("==")[0]
        for dependency in manifest["project"]["dependencies"]
        if str(dependency).startswith("crawlutron")
    }
    members = {entry["name"] for entry in roster() if entry["name"] != "crawlutron"}
    assert declared == members


def test_the_publish_matrix_is_the_selected_component_never_a_hand_typed_list() -> None:
    """Publish side-effect jobs matrix over the selected single component, never hand-typed names."""
    document = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    for name in ("publish-build", "publish", "install-graph", "sbom", "release-artifacts"):
        matrix = document["jobs"][name]["strategy"]["matrix"]
        rendered = " ".join(str(value) for value in matrix.values())
        assert "fromJSON(needs.released.outputs.selected)" in rendered, name
        assert "fromJSON(needs.released.outputs.packages)" not in rendered, name
        assert "fromJSON(needs.roster" not in rendered, name


def _mk_entry(name: str, version: str) -> dict[str, str]:
    return {
        "name": name,
        "selector": name,
        "version": version,
        "tag": f"{name}-v{version}",
        "path": ".",
    }


def test_selected_component_single_entry_no_tag_returns_that_entry() -> None:
    """Exactly one released entry with no explicit tag selects that component."""
    entries = [_mk_entry("crawlutron", "0.5.2")]
    assert selected_component(entries) == entries[0]


def test_selected_component_single_entry_matching_tag_returns_that_entry() -> None:
    """A single entry whose tag matches selects that component."""
    entries = [_mk_entry("crawlutron", "0.5.2")]
    assert selected_component(entries, "crawlutron-v0.5.2") == entries[0]


def test_selected_component_single_entry_nonmatching_tag_returns_none() -> None:
    """A tag that names no released entry fails closed (None)."""
    entries = [_mk_entry("crawlutron", "0.5.2")]
    assert selected_component(entries, "crawlutron-core-v0.4.0") is None


def test_selected_component_multiple_entries_no_tag_returns_none() -> None:
    """More than one released entry and no tag fails closed: ambiguous."""
    entries = [_mk_entry("crawlutron", "0.5.2"), _mk_entry("core", "0.4.0")]
    assert selected_component(entries) is None


def test_selected_component_multiple_entries_matching_tag_returns_that_entry() -> None:
    """An explicit tag selects exactly its entry from a multi-entry roster."""
    entries = [_mk_entry("crawlutron", "0.5.2"), _mk_entry("core", "0.4.0")]
    assert selected_component(entries, "core-v0.4.0") == entries[1]


def test_selected_component_multiple_entries_nonmatching_tag_returns_none() -> None:
    """A tag naming no entry among several fails closed."""
    entries = [_mk_entry("crawlutron", "0.5.2"), _mk_entry("core", "0.4.0")]
    assert selected_component(entries, "nonexistent-v1.0.0") is None


def test_selected_component_empty_entries_returns_none() -> None:
    """No released entries selects nothing, with or without a tag."""
    assert selected_component([]) is None
    assert selected_component([], "crawlutron-v0.5.2") is None
