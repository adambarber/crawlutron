"""Shared reply builders for the published-roster verifier rows: one shape per verdict input."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from scripts.release import verify_published as module
from tests._clocks import stepped_clock
from tests.release._verify_door import NOW, RUNNER, arrange, door, job, run_entry, workspace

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
    root = workspace(tmp_path)
    arrange(monkeypatch, module, execute, root)
    return module.verdict(root)


def stamp(minutes_ago: int = 0) -> str:
    """The API's own stamp for a run created that many minutes before the frozen clock."""
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def queued_door(created_at: str) -> Callable[[list[str]], subprocess.CompletedProcess[str]]:
    """The one-reply door for a queued leg whose single job is ``Publish one``."""
    execute, _ = door(
        pending_reply(status="queued", created_at=created_at), jobs_by_run={7: [job("Publish one")]}
    )
    return execute


def pending_word(
    reply: object,
    jobs_by_run: dict[int, list[dict[str, str]]] | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[int, str]:
    """The verdict for one scripted reply, as its code and its one pending line."""
    execute, _ = door(reply, jobs_by_run=jobs_by_run)
    code, lines = judged(tmp_path, monkeypatch, execute)
    assert len(lines) == 1, lines
    return code, lines[0]


def verdict_over_consecutive_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, execute, *, reads: int
) -> tuple[int, tuple[str, ...], list[float]]:
    """Read the verdict over a frozen clock that ticks one minute per roster read."""
    root = workspace(tmp_path)
    pauses: list[float] = []
    arrange(monkeypatch, module, execute, root, pauses)
    minutes = (NOW + timedelta(minutes=minute) for minute in range(reads))
    monkeypatch.setattr(module, "_now", stepped_clock(minutes))
    code, lines = module.verdict(root)
    return code, lines, pauses


def observed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, execute
) -> tuple[tuple[int, tuple[str, ...]], list[float]]:
    """The verdict beside the pauses it took, so a row proves it waited without ever sleeping."""
    root = workspace(tmp_path)
    pauses: list[float] = []
    arrange(monkeypatch, module, execute, root, pauses)
    return module.verdict(root), pauses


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
    arrange(monkeypatch, module, execute, root)
    real_verdict = module.verdict
    monkeypatch.setattr(module, "verdict", lambda: real_verdict(root))
