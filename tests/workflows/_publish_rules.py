"""Publish doors: trusted-publish authentication and cache-free ancestry."""

from __future__ import annotations

from collections.abc import Iterator

from tests.workflows._cache_keys import CACHE_ENDPOINTS
from tests.workflows._model import Job, PermissionLevel, PermissionScope, Step, Workflow
from tests.workflows._policy import Finding, RuleId

_PUBLISH_ACTION = "gh-action-pypi-publish"
#: Docker-action inputs that wire a credential through env, bypassing with.password.
_ENV_CREDENTIAL_INPUTS = frozenset({"INPUT_PASSWORD", "INPUT_USERNAME"})
# Actions whose sole purpose is restoring or saving a build cache.
_CACHE_ACTIONS = (*CACHE_ENDPOINTS, "/actions/prepare")


def _publish_step(job: Job) -> Step | None:
    """The first direct publish step in the job, when it has one."""
    return next((step for step in job.steps if step.uses and _PUBLISH_ACTION in step.uses), None)


def _finding(workflow: Workflow, job: Job, step: Step, detail: str) -> Finding:
    return Finding(
        RuleId.PUBLISH_TRUSTED_ONLY.value,
        workflow.stem,
        job.key,
        step.line,
        f"{workflow.path}:{step.line}: {detail}",
    )


def publish_trusted_only(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """Every publish step authenticates with Trusted Publishing.

    The OIDC flow needs the job's id-token grant and forbids a wired password:
    passing a password would silently disable the secretless flow.
    """
    publish = _publish_step(job)
    if publish is None:
        return
    if publish.with_.get("password") is not None:
        yield _finding(
            workflow,
            job,
            publish,
            "publish step wires a password; trusted publishing must ride the job's OIDC grant",
        )
    wired = sorted(str(key) for key in publish.env if str(key).upper() in _ENV_CREDENTIAL_INPUTS)
    if wired:
        yield _finding(
            workflow,
            job,
            publish,
            f"publish step wires {', '.join(wired)} through env; "
            "trusted publishing must ride the job's OIDC grant",
        )
    if job.permissions.get(PermissionScope.ID_TOKEN) != PermissionLevel.WRITE:
        yield _finding(
            workflow,
            job,
            publish,
            "publish job must grant id-token: write; the OIDC flow needs it to mint the upload credential",
        )


def _publishes(job: Job) -> bool:
    # Only direct publish steps are in scope; a publisher reached through a
    # reusable workflow call has its body in that called workflow, not here.
    return _publish_step(job) is not None


def _restores_cache(step: Step) -> bool:
    uses = step.uses or ""
    if any(marker in uses for marker in _CACHE_ACTIONS):
        return True
    if "astral-sh/setup-uv@" not in uses:
        return False
    if "enable-cache" not in step.with_:
        return True
    value = step.with_["enable-cache"]
    return value is True or (isinstance(value, str) and value.lower() == "true")


def _uploads_artifact(job: Job) -> bool:
    return any(step.uses and "actions/upload-artifact@" in step.uses for step in job.steps)


def _publish_ancestry(workflow: Workflow) -> set[str]:
    """Publishers and every artifact-producing job upstream through needs."""
    publishers = {key for key, item in workflow.jobs.items() if _publishes(item)}
    pending = list(publishers)
    seen: set[str] = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        item = workflow.jobs.get(key)
        # Pure gate jobs restore read-only caches (zizmor allows them) and
        # carry no artifact; only producers can pass a poisoned cache onward.
        if item is not None and (key in publishers or _uploads_artifact(item)):
            pending.extend(item.needs)
    return seen


def publish_no_cache_restore(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """Publish doors and their artifact builders restore no cache."""
    if job.key not in _publish_ancestry(workflow):
        return
    for step in job.steps:
        if _restores_cache(step):
            yield Finding(
                RuleId.PUBLISH_NO_CACHE_RESTORE.value,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: publish-ancestry job {job.key} "
                f"restores a cache via {step.uses}",
            )
