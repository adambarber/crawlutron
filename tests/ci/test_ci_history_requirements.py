"""Residual contract tests for CI jobs not covered by the typed workflow rules."""

from __future__ import annotations

import re

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT
WORKFLOW_PATH = SERVICE_ROOT / ".github" / "workflows" / "ci.yml"
CONFIG_PATH = SERVICE_ROOT / ".github" / "dependency-review-config.yml"
_CHANGES_OUTPUT_READER = re.compile(r"needs\.changes\.outputs\.([\w-]+)")


def _workflow_jobs() -> dict[str, object]:
    import yaml

    document = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    jobs = document["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def _steps(job: object) -> list[dict[str, object]]:
    assert isinstance(job, dict)
    steps = job["steps"]
    assert isinstance(steps, list)
    return [step for step in steps if isinstance(step, dict)]


def test_dependency_review_config_is_tracked() -> None:
    """The dependency-review config file must be tracked in the tree."""
    assert CONFIG_PATH.is_file()


def test_the_review_comment_matches_the_audit_job_export() -> None:
    """The config's prose and the audit job are one claim; an edit to either side reds here.

    It once said ``uv export --no-dev`` while the job exports ``--all-extras`` (#1994).
    """
    prose = read_file_text(CONFIG_PATH)
    assert "--no-dev" not in prose, "the audit job exports --all-extras; the comment must not claim otherwise"
    commands = "\n".join(str(step.get("run", "")) for step in _steps(_workflow_jobs()["audit"]))
    assert "uv export --frozen --all-extras" in commands, "the audit job lost its whole-closure export"


_CHANGES_OUTPUTS = "    outputs:\n      image: ${{ steps.image.outputs.build }}\n"


def _changes_output_census(document: str) -> tuple[set[str], set[str]]:
    """The changes job's declared outputs, and the ones some expression reads."""
    import yaml

    changes = yaml.safe_load(document)["jobs"]["changes"]
    declared = set(changes.get("outputs") or {})
    return declared, set(_CHANGES_OUTPUT_READER.findall(document))


def test_every_changes_output_is_both_declared_and_read() -> None:
    """A filter output nothing reads is dead; a guard on an undeclared one is silently false.

    The real-pbkdf2 consumers read a changes decision the producing job ignored,
    so a filter-empty PR dropped already-measured data and the floors failed.
    """
    document = read_file_text(WORKFLOW_PATH)
    declared, read = _changes_output_census(document)
    assert declared == read
    planted = document.replace(
        _CHANGES_OUTPUTS,
        "    outputs:\n      real-pbkdf2: ${{ github.event_name != 'pull_request' }}\n"
        "      image: ${{ steps.image.outputs.build }}\n",
    )
    assert planted != document, "the planted output did not apply"
    assert _changes_output_census(planted) == (declared | {"real-pbkdf2"}, read)
