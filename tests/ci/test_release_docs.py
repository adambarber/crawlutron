"""The release docs describe the publish auth the workflows actually use."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from tests._ci_contract import ENV_CREDENTIAL_INPUTS
from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_RELEASE_WORKFLOW = REPO_ROOT / ".github/workflows/release.yml"
_RELEASE_DOC = REPO_ROOT / "docs/RELEASE.md"
_PUBLISH_ACTION = "gh-action-pypi-publish"
#: Secret names the retired token flow read; no tracked doc may name them again.
_TOKEN_MARKERS = ("PYPI_API_TOKEN", "PYPI_TEST_API_TOKEN")


def _tracked_docs() -> Mapping[Path, str]:
    """Every tracked Markdown document, path to text."""
    return discovered_files(REPO_ROOT, "*.md", include_content=True)


def _credential_env(block: dict[str, object]) -> set[str]:
    """Credential-named env keys one block binds; GitHub inherits them downward."""
    env = block.get("env") or {}
    assert isinstance(env, dict), f"env must be a mapping, found {env!r}"
    return {str(key) for key in env if str(key).upper() in ENV_CREDENTIAL_INPUTS}


def _publish_steps(document: dict[str, object]) -> list[tuple[str, dict[str, object], dict[str, object]]]:
    """Every pypi-publish step as (job name, job record, step record)."""
    jobs = document.get("jobs")
    assert isinstance(jobs, dict), "release.yml declares no jobs"
    steps = [
        (str(name), job, step)
        for name, job in jobs.items()
        for step in (job.get("steps") or ())
        if _PUBLISH_ACTION in str(step.get("uses", ""))
    ]
    assert steps, "release.yml runs no publish step: the docs check would be vacuous"
    return steps


def _token_wiring(document: dict[str, object]) -> list[str]:
    """Credentials a publish step wires: with.password or env at any inheriting level."""
    wired: list[str] = []
    for name, job, step in _publish_steps(document):
        with_block = step.get("with") or {}
        if isinstance(with_block, dict) and "password" in with_block:
            wired.append(f"{name}: with.password")
        for level, block in (("workflow", document), ("job", job), ("step", step)):
            wired.extend(f"{name}: {level} env {key}" for key in sorted(_credential_env(block)))
    return wired


def _release_document(
    *,
    workflow_env: dict[str, object] | None = None,
    job_env: dict[str, object] | None = None,
    step_env: dict[str, object] | None = None,
    with_password: bool = False,
) -> dict[str, object]:
    """A minimal release document with one publish step wiring the named levels."""
    with_block: dict[str, object] = {"packages-dir": "dist/"}
    if with_password:
        with_block["password"] = "${{ secrets.TOKEN }}"
    step: dict[str, object] = {
        "name": "Publish",
        "uses": f"pypa/gh-action-pypi-publish@{'a' * 40}",
        "with": with_block,
    }
    if step_env is not None:
        step["env"] = step_env
    job: dict[str, object] = {"steps": [step]}
    if job_env is not None:
        job["env"] = job_env
    document: dict[str, object] = {"jobs": {"publish": job}}
    if workflow_env is not None:
        document["env"] = workflow_env
    return document


def test_no_tracked_doc_names_a_pypi_token() -> None:
    """Two copies of one fact drift: the token path is deleted, the docs must follow."""
    offenders = [
        path.relative_to(REPO_ROOT).as_posix()
        for path, text in _tracked_docs().items()
        if any(marker in text for marker in _TOKEN_MARKERS)
    ]
    assert not offenders, f"docs still describe the retired PyPI token flow: {offenders}"


def _assert_docs_match_wiring(document: dict[str, object], release_doc: str) -> None:
    """The document's wiring decides which auth story the release doc must tell."""
    wired = _token_wiring(document)
    if wired:
        assert any(marker in release_doc for marker in _TOKEN_MARKERS), (
            f"release.yml wires a token ({wired}) but docs/RELEASE.md names no token secret"
        )
    else:
        assert "Trusted Publishing" in release_doc, (
            "release.yml publishes with Trusted Publishing; docs/RELEASE.md must say so"
        )


def test_the_docs_name_the_same_publish_auth_as_the_workflow() -> None:
    """Mutant guard: a token restored to release.yml reds on docs/RELEASE.md."""
    document = yaml.safe_load(read_file_text(_RELEASE_WORKFLOW))
    assert isinstance(document, dict), "release.yml is not a workflow"
    _assert_docs_match_wiring(document, read_file_text(_RELEASE_DOC))


def test_the_docs_guard_names_a_wired_token() -> None:
    """Bite: a wired token with no doc mention reds, and one with a mention stays quiet."""
    document = _release_document(workflow_env={"INPUT_PASSWORD": "secret"}, with_password=True)
    with pytest.raises(AssertionError, match="names no token secret"):
        _assert_docs_match_wiring(document, "Trusted Publishing only")
    _assert_docs_match_wiring(document, "PYPI_API_TOKEN")


@pytest.mark.parametrize("level", ["workflow", "job", "step"])
def test_a_credential_env_is_wired_at_every_inheriting_level(level: str) -> None:
    """GitHub inherits env from workflow and job into the step: one level is not the scan."""
    env: dict[str, object] = {"INPUT_PASSWORD": "${{ secrets.TOKEN }}"}
    documents = {
        "workflow": _release_document(workflow_env=env),
        "job": _release_document(job_env=env),
        "step": _release_document(step_env=env),
    }
    assert _token_wiring(documents[level]) == [f"publish: {level} env INPUT_PASSWORD"]


def test_a_with_password_is_wired_alongside_env() -> None:
    """The with.password channel survives the env walk: both channels are named."""
    document = _release_document(workflow_env={"INPUT_USERNAME": "user"}, with_password=True)
    assert _token_wiring(document) == ["publish: with.password", "publish: workflow env INPUT_USERNAME"]


def test_a_benign_env_at_every_level_is_quiet() -> None:
    """The scan names credentials, not every env key: the boundary is exact."""
    document = _release_document(
        workflow_env={"ACTIONS_STEP_DEBUG": "true"},
        job_env={"ACTIONS_RUNNER_DEBUG": "true"},
        step_env={"ACTIONS_STEP_DEBUG": "true"},
    )
    assert _token_wiring(document) == []


def _missing_registry_hosts(text: str, hosts: tuple[str, ...]) -> list[str]:
    """Registry hosts the live roster publishes to that this document never names."""
    return [host for host in hosts if host not in text]


def _published_registry_hosts(monkeypatch: pytest.MonkeyPatch) -> tuple[str, ...]:
    """Every registry host the live target roster publishes to when Docker Hub is configured."""
    from scripts.release._common import registry_targets

    monkeypatch.setenv("DOCKERHUB_USERNAME", "hub-user")
    return tuple(host for host, *_rest in registry_targets("owner"))


def test_the_release_docs_name_every_published_registry_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The image and signing docs cannot hand-type one registry once two publish."""
    hosts = _published_registry_hosts(monkeypatch)
    assert len(hosts) >= 2, f"the roster lost a registry target: {hosts}"
    offenders = [
        f"{relative}: does not name {host}"
        for relative in ("docs/RELEASE.md", "docs/REHEARSAL.md")
        for host in _missing_registry_hosts(
            read_file_text(REPO_ROOT / relative),
            hosts,
        )
    ]
    assert not offenders, "; ".join(offenders)


def test_the_registry_doc_gate_bites_a_missing_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutant: drop docker.io from the doc text and the gate names the missing host."""
    hosts = _published_registry_hosts(monkeypatch)
    dropped = read_file_text(_RELEASE_DOC).replace("docker.io", "")
    assert _missing_registry_hosts(dropped, hosts) == ["docker.io"]
