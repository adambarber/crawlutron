"""Shared reply builders for the published-roster verifier rows: one shape per verdict input."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.release import verify_published as module
from tests.release._verify_door import RUNNER, arrange, door, job, run_entry, workspace

CONCLUSION_TAGS = ("crawlutron-v1.0.0", "one-v2.0.0")


def concluded(**kwargs) -> dict[str, object]:
    """Both roster legs at this commit, both concluded successfully."""
    return {"workflow_runs": [run_entry(tag, **kwargs) for tag in CONCLUSION_TAGS]}


def pending_reply(*, run_id: int = 7, status: str = "in_progress", **kwargs) -> dict[str, object]:
    """The umbrella concluded while one component leg is still unreconciled at this commit."""
    return {
        "workflow_runs": [
            run_entry("crawlutron-v1.0.0"),
            run_entry("one-v2.0.0", status, run_id=run_id, **kwargs),
        ]
    }


def running_jobs() -> dict[int, list[dict[str, str]]]:
    """The one leg a runner is serving: in progress, with a runner assigned to its job."""
    return {7: [job("Publish one to PyPI", "in_progress", RUNNER)]}


def judged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, execute) -> tuple[int, tuple[str, ...]]:
    """Arrange one planted reply and read the verdict over that scratch root."""
    arrange(monkeypatch, module, execute)
    return module.verdict(workspace(tmp_path))


def observed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, execute
) -> tuple[tuple[int, tuple[str, ...]], list[float]]:
    """The verdict beside the pauses it took, so a row proves it waited without ever sleeping."""
    pauses: list[float] = []
    arrange(monkeypatch, module, execute, pauses)
    return module.verdict(workspace(tmp_path)), pauses


def absent_specs() -> tuple[str, ...]:
    """The one package an index-absence reply withholds: the component, never the umbrella."""
    return ("one==2.0.0",)


def absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: object) -> tuple[int, tuple[str, ...]]:
    """The verdict for one index-absence reply: each such row plants only its own reply."""
    execute, _ = door(reply, absent=absent_specs())
    return judged(tmp_path, monkeypatch, execute)


def main_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, execute) -> None:
    """Arrange one reply and point ``main`` at a real verdict over the scratch root."""
    root = workspace(tmp_path)
    arrange(monkeypatch, module, execute)
    real_verdict = module.verdict
    monkeypatch.setattr(module, "verdict", lambda: real_verdict(root))
