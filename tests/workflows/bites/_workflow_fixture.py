"""Shared workflow fixtures for the publish bite suites."""

from __future__ import annotations

from collections.abc import Sequence

from tests.workflows._model import Job, Workflow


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


__all__ = ["release_workflow"]
