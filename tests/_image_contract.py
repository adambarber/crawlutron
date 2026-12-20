"""Shared readers for the image build contract: the Dockerfile and the workflows that build it."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from scripts.executables import BASH, require_executable
from tests._ci_contract import service_dockerfile
from tests._subprocess_helpers import run_cmd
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


def stage_by_alias(alias: str) -> str:
    """One stage's text, selected by its `AS <alias>` name."""
    stages = dockerfile_stages()
    matches = [stage for stage in stages if stage.splitlines()[0].rstrip().endswith(f"AS {alias}")]
    assert len(matches) == 1, f"expected one {alias} stage, found {len(matches)}"
    return matches[0]


def dockerignore() -> str:
    """The build context's allowlist, which lives at the context root."""
    return read_tracked(SERVICE_ROOT / ".dockerignore")


def workflow_document(name: str) -> dict[str, object]:
    """One workflow document, read through the suite's file door."""
    path = SERVICE_ROOT / ".github/workflows" / name
    document = yaml.safe_load(read_tracked(path))
    assert isinstance(document, dict), f"{name} is not a workflow document"
    return document


def _workflow_steps(name: str) -> list[dict[str, object]]:
    jobs = workflow_document(name).get("jobs")
    assert isinstance(jobs, dict)
    return [
        step
        for job in jobs.values()
        if isinstance(job, dict) and isinstance(job.get("steps"), list)
        for step in job["steps"]
        if isinstance(step, dict)
    ]


def image_build_steps(name: str) -> list[dict[str, object]]:
    """Every image-build step of one workflow."""
    return [step for step in _workflow_steps(name) if "docker/build-push-action" in str(step.get("uses", ""))]


def render(script: str, values: dict[str, str]) -> str:
    """The script with `${{ name }}` expressions replaced, refusing any leftover."""
    for expression, value in values.items():
        script = script.replace("${{ " + expression + " }}", value)
    assert "${{ " not in script, f"unrendered expression: {script}"
    return script


@dataclass(frozen=True)
class RunOptions:
    """Where and under which expressions one workflow step runs."""

    values: dict[str, str]
    cwd: Path
    env: dict[str, str] | None = None


def run_script(
    script: str,
    *,
    options: RunOptions,
    step_env: dict[str, str],
) -> dict[str, str]:
    """Execute one step's shell as GitHub would and return its declared outputs.

    GITHUB_OUTPUT points at /dev/stdout, so the step's own output stream is
    parsed exactly as GitHub parses the file, with no raw file read.
    """
    rendered_env = {key: render(value, options.values) for key, value in step_env.items()}
    completed = run_cmd(
        [require_executable(BASH), "-e", "-c", render(script, options.values)],
        cwd=options.cwd,
        env={**os.environ, **(options.env or {}), **rendered_env, "GITHUB_OUTPUT": "/dev/stdout"},
    )
    assert completed.returncode == 0, completed.stderr
    result: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            result[key] = value
    return result


def run_workflow_step(
    workflow_name: str,
    step_name: str,
    *,
    options: RunOptions,
) -> dict[str, str]:
    """Find one workflow step by name and run its shell like GitHub."""
    step = next(step for step in _workflow_steps(workflow_name) if step.get("name") == step_name)
    raw_env = step.get("env")
    step_env = {str(key): str(value) for key, value in raw_env.items()} if isinstance(raw_env, dict) else {}
    return run_script(str(step["run"]), options=options, step_env=step_env)
