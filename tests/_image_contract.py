"""Shared readers for the image build contract: the Dockerfile and the workflows that build it."""

from __future__ import annotations

from pathlib import Path

import yaml

from tests._ci_contract import service_dockerfile
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT

# The image definition, selected by the criterion the release build uses: the member declaring the
# service console script. A second app gaining a Dockerfile is not this app's concern.
DOCKERFILE_PATH = REPO_ROOT / service_dockerfile()


def read_tracked(path: Path) -> str:
    """One tracked file's text, through the suite's file door."""
    texts = discovered_files(path.parent, path.name, include_content=True)
    assert path in texts, f"{path} is not a tracked file"
    return texts[path]


def dockerfile_stages() -> list[str]:
    """The Dockerfile split at each FROM, so one stage is one chunk."""
    return read_tracked(DOCKERFILE_PATH).split("\nFROM ")


def workflow_document(name: str) -> dict[str, object]:
    """One workflow document, read through the suite's file door."""
    path = SERVICE_ROOT / ".github/workflows" / name
    document = yaml.safe_load(read_tracked(path))
    assert isinstance(document, dict), f"{name} is not a workflow document"
    return document


def image_build_steps(name: str) -> list[dict[str, object]]:
    """Every image-build step of one workflow."""
    jobs = workflow_document(name).get("jobs")
    assert isinstance(jobs, dict)
    return [
        step
        for job in jobs.values()
        if isinstance(job, dict) and isinstance(job.get("steps"), list)
        for step in job["steps"]
        if isinstance(step, dict) and "docker/build-push-action" in str(step.get("uses", ""))
    ]
