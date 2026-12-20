"""The image path filter: the container build is skipped only when its context cannot change."""

from __future__ import annotations

import pytest
import yaml

from tests._ci_contract import workflow_files
from tests._image_contract import (
    DOCKERFILE_PATH,
    SERVICE_ROOT,
    RunOptions,
    dockerfile_stages,
    image_build_steps,
    read_tracked,
    run_workflow_step,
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


def _instruction(line: str) -> tuple[str, str]:
    """One Dockerfile line as (uppercased instruction, arguments): instructions are case-insensitive."""
    words = line.split(maxsplit=1)
    if not words:
        return ("", "")
    return (words[0].upper(), words[1] if len(words) == 2 else "")


def _copy_sources(stage: str) -> set[str]:
    """The context paths one stage's plain COPY lines name."""
    sources: set[str] = set()
    for line in stage.splitlines():
        instruction, rest = _instruction(line)
        if instruction != "COPY" or "--from=" in rest:
            continue
        words = [word for word in rest.split() if not word.startswith("--")]
        sources |= {word.rstrip("/") for word in words[:-1]}
    return sources


def _copy_context_sources() -> set[str]:
    """Every path the image build context can see: plain COPY sources and .dockerignore."""
    sources = {".dockerignore", DOCKERFILE_PATH.relative_to(SERVICE_ROOT).as_posix()}
    for stage in dockerfile_stages():
        sources |= _copy_sources(stage)
    return sources


def _recipe_paths() -> set[str]:
    """The workflows that define the image build, derived from the build steps themselves."""
    directory = SERVICE_ROOT / ".github" / "workflows"
    return {
        f".github/workflows/{path.name}" for path in workflow_files(directory) if image_build_steps(path.name)
    }


def _covered(source: str, patterns: list[str]) -> bool:
    """Whether any filter pattern admits a path; `<dir>/**` covers the dir and below."""
    for pattern in patterns:
        if pattern == source:
            return True
        if pattern.endswith("/**") and (source == pattern[:-3] or source.startswith(pattern[:-2])):
            return True
    return False


def _uncovered(patterns: list[str]) -> list[str]:
    """Build inputs no filter pattern admits."""
    sources = _copy_context_sources() | _recipe_paths()
    return sorted(source for source in sources if not _covered(source, patterns))


def _unreadable_instructions(text: str) -> list[str]:
    """Lines the plain-COPY derivation cannot read: ADD, or the JSON-array COPY form."""
    offenders = []
    for line in text.splitlines():
        instruction, rest = _instruction(line)
        words = rest.split()
        while words and words[0].startswith("--"):
            words = words[1:]
        if instruction == "ADD" or (instruction == "COPY" and words and words[0].startswith("[")):
            offenders.append(line.strip())
    return offenders


def test_the_image_path_filter_covers_every_build_input() -> None:
    """The filter may only skip the build for paths no input can come from."""
    uncovered = _uncovered(_image_filter_patterns())
    assert not uncovered, f"the image path filter would skip changes to: {uncovered}"


def test_a_dropped_filter_row_is_named_by_the_derivation() -> None:
    """Kills the always-true guard: remove one row and exactly that source is reported."""
    patterns = [pattern for pattern in _image_filter_patterns() if pattern != "uvicorn-log-config.json"]
    assert _uncovered(patterns) == ["uvicorn-log-config.json"]


def test_a_lowercase_copy_instruction_is_still_a_context_source() -> None:
    """Dockerfile instructions are case-insensitive; a lowercase copy must count."""
    stage = "FROM base AS probe\ncopy packages/ ./packages/\n"
    assert _copy_sources(stage) == {"packages"}


@pytest.mark.parametrize(
    "line",
    ["ADD packages/ /p", 'COPY ["packages/", "/p"]', 'copy --from=x ["packages/", "/p"]'],
)
def test_the_context_derivation_refuses_the_forms_it_cannot_read(line: str) -> None:
    """ADD and JSON-array COPY are invisible to the plain-COPY parser, so they are refused."""
    assert _unreadable_instructions(f"FROM x\n{line}\n") == [line]


def test_the_live_dockerfile_uses_only_the_readable_forms() -> None:
    assert not _unreadable_instructions(read_tracked(DOCKERFILE_PATH))


@pytest.mark.parametrize(
    ("event", "changed", "expected"),
    [
        ("pull_request", "false", "false"),
        ("pull_request", "true", "true"),
        ("workflow_dispatch", "false", "true"),
        ("push", "false", "true"),
    ],
)
def test_only_a_pull_request_diff_can_skip_the_image(
    event: str, changed: str, expected: str, tmp_path
) -> None:
    """A dispatch or push ref has no meaningful diff base, so it must always build."""
    outputs = run_workflow_step(
        "ci.yml",
        "Decide whether the container build can be skipped",
        options=RunOptions(
            values={"github.event_name": event, "steps.filter.outputs.image": changed}, cwd=tmp_path
        ),
    )
    assert outputs == {"build": expected}


def test_the_packaging_build_runs_only_when_the_filter_admits_the_change() -> None:
    """An inverted condition would skip exactly the changes the image depends on."""
    builds = image_build_steps("packaging.yml")
    assert builds, "packaging.yml has no image build step"
    for step in builds:
        assert step.get("if") == "${{ inputs.image == 'true' }}", (
            f"the image build must run on the image filter, got {step.get('if')!r}"
        )
