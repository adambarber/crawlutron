"""The post-release verifier's workflow contract: trigger, scopes, ownership, audit."""

from __future__ import annotations

from scripts.release.verify_published import LEG_WAIT_MINUTES
from scripts.walk_primitives import read_file_text
from tests._workflow_documents import jobs, mapping, runner_steps, triggers, workflow_document
from tests.chokepoint_paths import REPO_ROOT

WORKFLOWS = REPO_ROOT / ".github/workflows"
RELEASE = workflow_document(WORKFLOWS / "release.yml")
VERIFY = workflow_document(WORKFLOWS / "release-verify.yml")


def test_the_workflow_fires_only_on_the_release_run_and_holds_read_scopes() -> None:
    """A fork trigger or a write scope here would let untrusted code verify a roster."""
    on = mapping(triggers(VERIFY), "the verify trigger")
    assert set(on) == {"workflow_run"}
    workflow_run = mapping(on["workflow_run"], "workflow_run")
    assert workflow_run["types"] == ["completed"]
    assert workflow_run["workflows"] == [RELEASE["name"]]
    assert triggers(RELEASE).keys() == {"push", "workflow_dispatch"}

    assert mapping(VERIFY["permissions"], "permissions") == {"contents": "read", "actions": "read"}
    job = jobs(VERIFY)["verify"]
    assert mapping(job["permissions"], "job permissions") == {"contents": "read", "actions": "read"}


def test_the_checkout_is_the_default_branch_with_full_history_tags_and_no_credentials() -> None:
    """The event SHA is never checked out; full history and tags let the verifier read its tags."""
    steps = runner_steps(jobs(VERIFY)["verify"])
    checkout = steps[0]
    assert str(checkout["uses"]).startswith("actions/checkout@")
    with_ = mapping(checkout["with"], "checkout inputs")
    assert "ref" not in with_
    assert with_["fetch-depth"] == 0
    assert with_["fetch-tags"] is True
    assert with_["persist-credentials"] is False
    run = steps[2]
    assert mapping(run["env"], "run env")["HEAD_SHA"] == "${{ github.event.workflow_run.head_sha }}"


def test_the_job_refuses_a_run_whose_head_repository_is_not_this_repository() -> None:
    """Defence in depth: a fork's workflow_run record never reaches the verify job."""
    job = jobs(VERIFY)["verify"]
    assert job["if"] == "${{ github.event.workflow_run.head_repository.full_name == github.repository }}"


def test_the_job_runs_the_verifier_script_and_nothing_else() -> None:
    """The logic lives in the script, so the workflow stays a thin door."""
    steps = runner_steps(jobs(VERIFY)["verify"])
    runs = [str(step.get("run", "")) for step in steps if step.get("run")]
    assert runs == ["python3 -m scripts.release.verify_published"]
    forbidden = ("twine", "pypi-publish", "gh release create", "uv publish", "docker push")
    assert not any(word in run for run in runs for word in forbidden)


def test_the_verify_job_is_checkout_setup_and_our_module_and_no_fourth_step() -> None:
    """What the zizmor justification states as provenance, pinned as the job's three steps.

    A fourth step -- a downloaded artifact, an upload, a shell script -- would quietly make
    that sentence less true.
    """
    verify_jobs = jobs(VERIFY)
    assert set(verify_jobs) == {"verify"}
    steps = runner_steps(verify_jobs["verify"])
    uses = [str(step["uses"]).split("@", 1)[0] for step in steps if "uses" in step]
    runs = [str(step["run"]) for step in steps if "run" in step]

    assert (len(steps), uses, runs) == (
        3,
        ["actions/checkout", "actions/setup-python"],
        ["python3 -m scripts.release.verify_published"],
    )
    assert not any("download-artifact" in use or "upload-artifact" in use for use in uses)


def test_the_trigger_stays_the_one_release_completion_and_the_job_outlives_the_wait() -> None:
    """The wait lives in the module: no second trigger, no continue-on-error, a job that outlasts it."""
    assert set(mapping(triggers(VERIFY), "the verify trigger")) == {"workflow_run"}
    job = jobs(VERIFY)["verify"]
    timeout = int(str(job["timeout-minutes"]))
    assert timeout >= LEG_WAIT_MINUTES + 10, timeout
    assert "continue-on-error" not in job


def test_the_workflow_and_the_script_are_owned_and_zizmor_covers_the_trigger() -> None:
    """A new workflow with no CODEOWNERS entry or no audit posture is an ownerless surface."""
    codeowners = read_file_text(REPO_ROOT / ".github/CODEOWNERS")
    assert ".github/workflows/release-verify.yml @adambarber" in codeowners
    assert "scripts/release/verify_published.py @adambarber" in codeowners
    policy = read_file_text(REPO_ROOT / ".github/zizmor.yml")
    assert "dangerous-triggers:" in policy
    assert "- release-verify.yml" in policy


def test_the_zizmor_justification_states_provenance_and_not_absence() -> None:
    """The sentence and its rows answer each other: an absence claim dies with the next `run:` line."""
    policy = read_file_text(REPO_ROOT / ".github/zizmor.yml")
    assert "executes no code" not in policy
    assert "scripts/release/verify_published.py" in policy
    assert "head SHA" in policy
    assert "contents and actions read" in policy
    assert "default branch" in policy
    assert "git tag --points-at" in policy
