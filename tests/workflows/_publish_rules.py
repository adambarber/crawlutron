"""Publish doors: the empty-token guard and cache-free ancestry."""

from __future__ import annotations

import re
from collections.abc import Iterator

from tests.workflows._cache_keys import CACHE_ENDPOINTS
from tests.workflows._model import Job, Step, Workflow
from tests.workflows._policy import Finding, RuleId

_PUBLISH_ACTION = "gh-action-pypi-publish"
# Actions whose sole purpose is restoring or saving a build cache.
_CACHE_ACTIONS = (*CACHE_ENDPOINTS, "/actions/prepare")
_SECRET_EXPRESSION = re.compile(r"\$\{\{\s*secrets\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_EXIT_NONZERO = re.compile(r"\bexit\s+[1-9]\d*\b")


def _publish_step(job: Job) -> Step | None:
    """The first direct publish step in the job, when it has one."""
    return next((step for step in job.steps if step.uses and _PUBLISH_ACTION in step.uses), None)


def _secret_from(publish: Step) -> str | None:
    """The repository secret the publish step authenticates with."""
    password = publish.with_.get("password")
    if not isinstance(password, str):
        return None
    match = _SECRET_EXPRESSION.fullmatch(password.strip())
    return match.group(1) if match else None


def _bound_names(step: Step, secret: str) -> tuple[str, ...]:
    """Env names this step binds from the secret, so its script never sees the expression."""
    names: list[str] = []
    for name, value in step.env.items():
        if not isinstance(value, str):
            continue
        match = _SECRET_EXPRESSION.fullmatch(value.strip())
        if match and match.group(1) == secret:
            names.append(name)
    return tuple(names)


def _zero_test(name: str) -> re.Pattern[str]:
    return re.compile(rf'-z\s+"\$(?:\{{{re.escape(name)}\}}|{re.escape(name)})"')


def _expansion(name: str) -> re.Pattern[str]:
    return re.compile(rf"\$\{{?{re.escape(name)}\b")


def _expands_outside(run: str, names: tuple[str, ...], spans: list[tuple[int, int]]) -> bool:
    """True when the script expands the secret anywhere but the -z presence test."""
    for name in names:
        if f"secrets.{name}" in run:
            return True
        for match in _expansion(name).finditer(run):
            inside = any(start <= match.start() and match.end() <= end for start, end in spans)
            if not inside:
                return True
    return False


def _guard_problems(step: Step, secret: str) -> list[str]:
    """Every reason this step cannot refuse an empty secret, named separately."""
    if step.uses:
        return ["the guard is an action, so its script cannot be verified"]
    run = step.run or ""
    names = _bound_names(step, secret)
    problems: list[str] = []
    if step.if_ is not None:
        problems.append("the guard carries a step-level if that can skip the refusal")
    spans = [match.span() for name in names for match in _zero_test(name).finditer(run)]
    if not spans:
        problems.append("the guard never tests the secret with -z")
        return problems
    if _expands_outside(run, names, spans):
        problems.append("the guard expands the secret outside the -z presence test")
    if "::error::" not in run:
        problems.append("the guard refuses without a named ::error:: annotation")
    if not _EXIT_NONZERO.search(run):
        problems.append("the guard does not exit non-zero")
    return problems


def _finding(workflow: Workflow, job: Job, step: Step, detail: str) -> Finding:
    return Finding(
        RuleId.PUBLISH_REQUIRES_TOKEN_SECRET.value,
        workflow.stem,
        job.key,
        step.line,
        f"{workflow.path}:{step.line}: {detail}",
    )


def publish_requires_token_secret(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """Every publish job refuses an empty token secret before it uploads."""
    publish = _publish_step(job)
    if publish is None:
        return
    secret = _secret_from(publish)
    if secret is None:
        # The token-at-publish decision owns a password that is not wired at all.
        return
    index = job.steps.index(publish)
    before = [step for step in job.steps[:index] if _bound_names(step, secret)]
    if not before:
        after = [step for step in job.steps[index + 1 :] if _bound_names(step, secret)]
        where = "after the publish step" if after else "nowhere"
        culprit = after[0] if after else publish
        yield _finding(workflow, job, culprit, f"no empty-token guard for {secret}: the guard is {where}")
        return
    for step in before:
        problems = _guard_problems(step, secret)
        if problems:
            yield _finding(workflow, job, step, "; ".join(problems))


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
