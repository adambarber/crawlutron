"""Reading a workflow document: the one parser every CI enforcement check shares."""

from __future__ import annotations

from pathlib import Path

import yaml

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files


def workflow_document(path: Path) -> dict[object, object]:
    """One workflow file, parsed. The single reader, so every check sees one shape."""
    document = yaml.safe_load(read_file_text(path))
    assert isinstance(document, dict), f"{path.name} is not a workflow"
    return document


def mapping(value: object, what: str) -> dict[str, object]:
    """A workflow block narrowed to a string-keyed mapping, or a named refusal."""
    assert isinstance(value, dict), f"the workflow must declare {what}"
    return {str(key): item for key, item in value.items()}


def steps(job: object) -> list[dict[str, object]]:
    """One job's step records, each narrowed to a string-keyed mapping."""
    steps = mapping(job, "a job").get("steps")
    assert isinstance(steps, list)
    return [mapping(step, "a step") for step in steps]


def jobs(document: dict[object, object]) -> dict[str, dict[str, object]]:
    """One workflow's jobs, each narrowed to a string-keyed mapping."""
    raw = document.get("jobs")
    assert isinstance(raw, dict), "the workflow declares no jobs"
    return {str(name): job for name, job in raw.items() if isinstance(job, dict)}


def runner_steps(job: object) -> list[dict[str, object]]:
    """A job's steps, or none when the job is a reusable-workflow call."""
    return steps(job) if mapping(job, "a job").get("steps") is not None else []


def triggers(document: dict[object, object]) -> dict[str, object]:
    """The ``on`` block as a mapping, from each spelling GitHub accepts.

    YAML 1.1 parses the bare key ``on`` as boolean ``True``; a single string or a list is
    shorthand for a trigger with no configuration, so both become the equivalent mapping.
    """
    raw = document.get("on")
    if raw is None:
        raw = document.get(True)
    if isinstance(raw, str):
        return {raw: {}}
    if isinstance(raw, list):
        return {name: {} for name in raw if isinstance(name, str)}
    return mapping(raw, "an 'on' trigger")


_DOC_REFERENCE_EXCLUSIONS = {
    "CHANGELOG.md": "a record of what shipped; its citations name modules that were refactored away",
    # Renamed from CHANGELOG.md in #561; same nature -- a historical record
    # quoting the tree as it stood when each release shipped.
    "CHANGELOG-legacy.md": "a historical record quoting the tree it shipped",
    "docs/reviews/ADVERSARIAL_REVIEW_BROWSER_CRAWLER.md": "a dated review quoting the tree it reviewed",
    "docs/review-and-refactoring-plan.md": "stamped ARCHIVED; describes a topology that no longer exists",
    "docs/2026-09-15-performance-review.md": "a dated performance review quoting the tree it measured",
}


def _markdown_documents() -> list[str]:
    """Tracked *.md only -- an untracked task brief must not red the doc gate."""
    return [str(document.relative_to(REPO_ROOT)) for document in discovered_files(REPO_ROOT, "*.md")]


def _live_documents() -> list[str]:
    """Every markdown file that is not a stated exception; derived, not enumerated."""
    return [name for name in _markdown_documents() if name not in _DOC_REFERENCE_EXCLUSIONS]
