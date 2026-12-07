"""Trusted-publish bites: a wired password and a missing grant are each named."""

from __future__ import annotations

import pytest

from tests.workflows._model import Job, PermissionLevel, PermissionScope, Step, Workflow, workflow
from tests.workflows._policy import Finding
from tests.workflows._publish_rules import publish_trusted_only

_PIN = "a" * 40
_TOKEN = "${{ secrets.TOKEN }}"
_LIVE = (("ci", "testpypi"), ("release", "publish"))


def _publish(with_: dict[str, object] | None = None, env: dict[str, object] | None = None) -> Step:
    return Step.create(
        {
            "name": "Publish",
            "line": 130,
            "uses": f"pypa/gh-action-pypi-publish@{_PIN}",
            "with": {"packages-dir": "dist/"} if with_ is None else with_,
            "env": env or {},
        }
    )


def _job(*steps: Step, **fields: object) -> Job:
    raw: dict[str, object] = {
        "key": "publish",
        "workflow": "release",
        "line": 100,
        "runs-on": "ubuntu-24.04",
        "timeout-minutes": 10,
        "steps": list(steps),
    }
    raw.update(fields)
    return Job.create(raw)


def _workflow(job: Job, env: dict[str, object] | None = None) -> Workflow:
    raw: dict[str, object] = {
        "stem": "release",
        "path": ".github/workflows/release.yml",
        "name": "release",
        "on": {"push": {}},
        "jobs": {job.key: job},
    }
    if env is not None:
        raw["env"] = env
    return Workflow.create(raw)


def _findings(**fields: object) -> list[Finding]:
    job = _job(_publish(), **fields)
    return list(publish_trusted_only(_workflow(job), job))


def _findings_with(with_: dict[str, object], **fields: object) -> list[Finding]:
    job = _job(_publish(with_), **fields)
    return list(publish_trusted_only(_workflow(job), job))


def _findings_with_env(env: dict[str, object], **fields: object) -> list[Finding]:
    job = _job(_publish(env=env), **fields)
    return list(publish_trusted_only(_workflow(job), job))


_GRANTED = {"contents": "read", "id-token": "write"}


@pytest.mark.parametrize("key", ["INPUT_PASSWORD", "INPUT_USERNAME"])
def test_an_env_wired_credential_is_named(key: str) -> None:
    """Docker-action inputs arrive as env: a token with no with.password still counts."""
    findings = _findings_with_env({key: _TOKEN}, permissions=_GRANTED)
    assert findings, f"{key} wired a credential and the rule stayed quiet"
    assert findings[0].rule == "publish-trusted-only"
    assert key in findings[0].message
    assert "release.yml:130" in findings[0].message


def test_an_unrelated_env_is_quiet() -> None:
    """The refusal is the credential inputs, not every env key: the boundary is exact."""
    findings = _findings_with_env({"ACTIONS_STEP_DEBUG": "true"}, permissions=_GRANTED)
    assert findings == []


@pytest.mark.parametrize("key", ["INPUT_PASSWORD", "INPUT_USERNAME"])
def test_a_workflow_level_env_credential_is_named(key: str) -> None:
    """GitHub inherits workflow env into every step: the rule must read that level too."""
    job = _job(_publish(), permissions=_GRANTED)
    findings = list(publish_trusted_only(_workflow(job, {key: _TOKEN}), job))
    assert findings, f"{key} at workflow level wired a credential and the rule stayed quiet"
    assert key in findings[0].message


def test_a_benign_workflow_level_env_is_quiet() -> None:
    """A workflow-level env that names no credential stays quiet, like the step-level one."""
    job = _job(_publish(), permissions=_GRANTED)
    findings = list(publish_trusted_only(_workflow(job, {"ACTIONS_STEP_DEBUG": "true"}), job))
    assert findings == []


@pytest.mark.parametrize(
    "password",
    [_TOKEN, "${{secrets.PYPI_API_TOKEN}}", "literal-password"],
)
def test_a_wired_password_is_named(password: str) -> None:
    """Any password value, secret or literal, disables the secretless flow."""
    findings = _findings_with({"packages-dir": "dist/", "password": password})
    assert findings
    assert findings[0].rule == "publish-trusted-only"
    assert "wires a password" in findings[0].message
    assert "release.yml:130" in findings[0].message


@pytest.mark.parametrize(
    "permissions",
    [{}, {"contents": "read"}, {"contents": "read", "id-token": "read"}],
)
def test_a_missing_id_token_grant_is_named(permissions: dict[str, str]) -> None:
    """The OIDC flow mints nothing without the job's id-token: write grant."""
    findings = _findings(permissions=permissions)
    assert findings
    assert "id-token: write" in findings[0].message


def test_both_findings_fire_independently() -> None:
    """A broken job is refused by both clauses, not the first one only."""
    findings = _findings_with(
        {"password": _TOKEN},
        permissions={"contents": "read"},
    )
    messages = " ".join(item.message for item in findings)
    assert "wires a password" in messages
    assert "id-token: write" in messages
    assert len(findings) == 2


def test_a_trusted_publish_job_is_quiet() -> None:
    granted = {"contents": "read", "id-token": "write"}
    findings = _findings_with({"packages-dir": "dist/"}, permissions=granted)
    assert findings == []


def test_a_job_that_publishes_nothing_is_quiet() -> None:
    battery = workflow("ci").jobs["battery"]
    assert not list(publish_trusted_only(workflow("ci"), battery))


@pytest.mark.parametrize(("stem", "key"), _LIVE)
def test_the_live_publish_jobs_ride_trusted_publishing(stem: str, key: str) -> None:
    """The live publish doors authenticate with the job's OIDC grant alone."""
    live = workflow(stem)
    job = live.jobs[key]
    assert not list(publish_trusted_only(live, job))
    publish = next(step for step in job.steps if step.uses and "gh-action-pypi-publish" in step.uses)
    assert "password" not in publish.with_
    assert job.permissions[PermissionScope.ID_TOKEN] == PermissionLevel.WRITE
