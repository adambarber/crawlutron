"""Shared workflow fixtures for the workflow bite suites."""

from __future__ import annotations

from collections.abc import Sequence

from tests.workflows._model import JOBS, Job, Step, Workflow

SAMPLE_JOB: Job = next(job for job in JOBS if job.steps)
FIELD_ALIASES = {"if_": "if", "with_": "with", "continue_on_error": "continue-on-error"}


def mutate_sample(**changes: object) -> Job:
    """A copy of the canonical sample job with ``changes`` applied."""
    return SAMPLE_JOB.model_copy(update=changes)


def step_with(**changes: object) -> Step:
    """The sample's first step rebuilt with keyword aliases and a run/uses swap."""
    raw = dict(SAMPLE_JOB.steps[0].model_dump(by_alias=True))
    raw.update({FIELD_ALIASES.get(key, key): value for key, value in changes.items()})
    if "uses" in changes:
        raw.pop("run", None)
    if "run" in changes:
        raw.pop("uses", None)
    return Step.create(raw)


def release_workflow(jobs: Sequence[Job], *, env: dict[str, object] | None = None) -> Workflow:
    """The release workflow projection carrying ``jobs`` and optional ``env``."""
    raw: dict[str, object] = {
        "stem": "release",
        "path": ".github/workflows/release.yml",
        "name": "release",
        "on": {"push": {}},
        "jobs": {job.key: job for job in jobs},
    }
    if env is not None:
        raw["env"] = env
    return Workflow.create(raw)


__all__ = [
    "FIELD_ALIASES",
    "SAMPLE_JOB",
    "mutate_sample",
    "release_workflow",
    "step_with",
]
