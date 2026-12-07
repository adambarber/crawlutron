"""The release docs describe the publish auth the workflows actually use."""

from __future__ import annotations

from pathlib import Path

import yaml

from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_RELEASE_WORKFLOW = REPO_ROOT / ".github/workflows/release.yml"
_RELEASE_DOC = REPO_ROOT / "docs/RELEASE.md"
_PUBLISH_ACTION = "gh-action-pypi-publish"
#: Secret names the retired token flow read; no tracked doc may name them again.
_TOKEN_MARKERS = ("PYPI_API_TOKEN", "PYPI_TEST_API_TOKEN")
#: Docker-action inputs that wire a credential through env, not with.password.
_ENV_CREDENTIAL_INPUTS = frozenset({"INPUT_PASSWORD", "INPUT_USERNAME"})


def _tracked_docs() -> dict[Path, str]:
    """Every tracked Markdown document, path to text."""
    return discovered_files(REPO_ROOT, "*.md", include_content=True)


def _publish_steps() -> list[dict[str, object]]:
    """Every pypi-publish step in release.yml, as raw YAML records."""
    document = yaml.safe_load(read_file_text(_RELEASE_WORKFLOW))
    steps: list[dict[str, object]] = []
    for job in document["jobs"].values():
        for step in job.get("steps") or ():
            if _PUBLISH_ACTION in str(step.get("uses", "")):
                steps.append(step)
    assert steps, "release.yml runs no publish step: the docs check would be vacuous"
    return steps


def _token_wiring(step: dict[str, object]) -> list[str]:
    """Credentials a publish step wires: with.password or Docker-action env inputs."""
    wired: list[str] = []
    with_block = step.get("with") or {}
    if isinstance(with_block, dict) and "password" in with_block:
        wired.append("with.password")
    env = step.get("env") or {}
    if isinstance(env, dict):
        wired.extend(str(key) for key in env if str(key).upper() in _ENV_CREDENTIAL_INPUTS)
    return wired


def test_no_tracked_doc_names_a_pypi_token() -> None:
    """Two copies of one fact drift: the token path is deleted, the docs must follow."""
    offenders = [
        path.relative_to(REPO_ROOT).as_posix()
        for path, text in _tracked_docs().items()
        if any(marker in text for marker in _TOKEN_MARKERS)
    ]
    assert not offenders, f"docs still describe the retired PyPI token flow: {offenders}"


def test_the_docs_name_the_same_publish_auth_as_the_workflow() -> None:
    """Mutant guard: a token restored to release.yml reds on docs/RELEASE.md."""
    wired = [wiring for step in _publish_steps() for wiring in _token_wiring(step)]
    release_doc = read_file_text(_RELEASE_DOC)
    if wired:
        assert any(marker in release_doc for marker in _TOKEN_MARKERS), (
            f"release.yml wires a token ({wired}) but docs/RELEASE.md names no token secret"
        )
    else:
        assert "Trusted Publishing" in release_doc, (
            "release.yml publishes with Trusted Publishing; docs/RELEASE.md must say so"
        )
