"""The image path filter: the container build is skipped only when its context cannot change."""

from __future__ import annotations

import yaml

from tests._image_contract import (
    DOCKERFILE_PATH,
    SERVICE_ROOT,
    dockerfile_stages,
    image_build_steps,
    workflow_document,
)


def _image_filter_patterns() -> list[str]:
    """The `image` path filter ci.yml declares for the container build."""
    jobs = workflow_document("ci.yml").get("jobs")
    assert isinstance(jobs, dict)
    changes = jobs.get("changes")
    assert isinstance(changes, dict)
    steps = [step for step in changes.get("steps", ()) if isinstance(step, dict)]
    step = next(step for step in steps if "dorny/paths-filter" in str(step.get("uses", "")))
    with_ = step.get("with")
    assert isinstance(with_, dict)
    filters = yaml.safe_load(str(with_["filters"]))
    assert isinstance(filters, dict) and isinstance(filters.get("image"), list)
    return [str(pattern) for pattern in filters["image"]]


def _context_sources() -> set[str]:
    """Every path the image build context can see: Dockerfile COPY sources and .dockerignore."""
    sources = {".dockerignore", DOCKERFILE_PATH.relative_to(SERVICE_ROOT).as_posix()}
    for stage in dockerfile_stages():
        for line in stage.splitlines():
            if not line.startswith("COPY ") or "--from=" in line:
                continue
            words = [word for word in line.split() if not word.startswith("--")]
            sources |= {word.rstrip("/") for word in words[1:-1]}
    return sources


def _uncovered(patterns: list[str]) -> list[str]:
    """Context sources no filter pattern admits; `<dir>/**` covers the dir and below."""

    def covered(source: str) -> bool:
        for pattern in patterns:
            if pattern == source:
                return True
            if pattern.endswith("/**") and (source == pattern[:-3] or source.startswith(pattern[:-2])):
                return True
        return False

    return sorted(source for source in _context_sources() if not covered(source))


def test_the_image_path_filter_covers_every_build_context_source() -> None:
    """The filter may only skip the build for paths the context cannot see."""
    uncovered = _uncovered(_image_filter_patterns())
    assert not uncovered, f"the image path filter would skip changes to: {uncovered}"


def test_a_dropped_filter_row_is_named_by_the_derivation() -> None:
    """Kills the always-true guard: remove one row and exactly that source is reported."""
    patterns = [pattern for pattern in _image_filter_patterns() if pattern != "uvicorn-log-config.json"]
    assert _uncovered(patterns) == ["uvicorn-log-config.json"]


def test_the_packaging_build_runs_only_when_the_filter_admits_the_change() -> None:
    """An inverted condition would skip exactly the changes the image depends on."""
    builds = image_build_steps("packaging.yml")
    assert builds, "packaging.yml has no image build step"
    for step in builds:
        assert step.get("if") == "${{ inputs.image == 'true' }}", (
            f"the image build must run on the image filter, got {step.get('if')!r}"
        )
