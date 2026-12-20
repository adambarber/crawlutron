"""Shared frontier-window worker helpers."""

from __future__ import annotations

from crawlutron.models.json_value import JsonValue


def job_policy(max_pages: int) -> dict[str, JsonValue]:
    """The whole-site policy dict the runner suite passes to job seeding."""
    return {"limits": {"max_depth": 0, "max_pages": max_pages, "respect_robots": False}}


__all__ = ["job_policy"]
