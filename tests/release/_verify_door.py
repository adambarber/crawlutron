"""Shared doubles for the published-roster verifier's behavioural tests."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.release._scratch_repo import commit, stand_up, tag, write

#: A syntactically real commit id; built from characters so the tree holds no pin literal.
HEAD_SHA = "a" * 40
GITHUB_REPOSITORY = "adambarber/crawlutron"
RUN_URL = "https://github.com/adambarber/crawlutron/actions/runs/49450857960"
#: #2301's cli leg sat queued from this instant; 50 minutes later no runner had arrived.
CREATED = "2026-12-15T03:18:58Z"
NOW = datetime(2026, 12, 15, 4, 8, 58, tzinfo=UTC)
#: A started job: a runner was assigned, so the leg is queueing rather than stalled.
RUNNER = "GitHub Actions 4"


def workspace(tmp_path: Path) -> Path:
    """A committed clean-room workspace: root ``crawlutron`` plus member ``one``, both tagged."""
    root = stand_up(tmp_path / "repo")
    write(
        root / "packages/one/pyproject.toml",
        '[project]\nname = "one"\nversion = "2.0.0"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/one_mod"]\n',
    )
    write(root / "packages/one/src/one_mod/__init__.py", "")
    commit(root, "one ships one_mod")
    tag(root, "crawlutron-v1.0.0")
    tag(root, "one-v2.0.0")
    return root


def result(returncode: int, stderr: str = "", stdout: str = "") -> subprocess.CompletedProcess[str]:
    """A stand-in CompletedProcess carrying only the verdict and the report."""
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def run_entry(
    tag: str = "",
    status: str = "completed",
    *,
    run_id: int = 1,
    url: str = RUN_URL,
    created_at: str = CREATED,
    conclusion: str = "success",
    path: str = ".github/workflows/release.yml",
) -> dict[str, object]:
    """One Actions API run record, with the fields the verifier reads."""
    return {
        "id": run_id,
        "path": path,
        "head_branch": tag,
        "status": status,
        "conclusion": "" if status != "completed" else conclusion,
        "created_at": created_at,
        "html_url": url,
    }


def job(name: str, status: str = "queued", runner: str = "") -> dict[str, str]:
    """One job record: a queued job with no runner is what a stall looks like."""
    return {"name": name, "status": status, "runner_name": runner}


def door(
    runs: object,
    *,
    absent: tuple[str, ...] = (),
    broken: tuple[str, ...] = (),
    install_error: str = "",
    jobs_by_run: dict[int, list[dict[str, str]]] | None = None,
):
    """An ``_execute`` double keyed by command shape; a command never meant to run aborts."""
    commands: list[list[str]] = []
    per_run = jobs_by_run or {}
    queue = list(runs) if isinstance(runs, list) else [runs]

    def reply() -> object:
        """The next run reply, holding the last one once a short sequence is spent."""
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def execute(command: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(list(command))
        if command[0] == "gh":
            path = command[2]
            if "/jobs" in path:
                run_id = int(path.split("/runs/")[1].split("/jobs")[0])
                return result(0, stdout=json.dumps({"jobs": per_run.get(run_id, [])}))
            return result(0, stdout=json.dumps(reply()))
        if "venv" in command:
            return result(0)
        if "--dry-run" in command:
            offered = [spec for spec in command[5:] if spec not in absent]
            return result(0 if len(offered) == len(command[5:]) else 1, "ERROR: No matching distribution")
        if command[1] == "install":
            return result(1, install_error) if install_error else result(0)
        if command[1] == "-c":
            module = command[2].removeprefix("import ")
            return result(1, traceback_for(module)) if module in broken else result(0)
        raise AssertionError(f"command the verifier should not run: {command}")

    return execute, commands


def traceback_for(module: str) -> str:
    """The three lines CPython prints for a failed ``python -c "import x"``, in that order."""
    return (
        "Traceback (most recent call last):\n"
        f'  File "<string>", line 1, in <module>\n'
        f"ModuleNotFoundError: No module named '{module}'"
    )


def arrange(monkeypatch: pytest.MonkeyPatch, module, execute, pauses: list[float] | None = None) -> None:
    """Point the module at the door, a recording pause and a fixed clock; no row sleeps."""
    monkeypatch.setenv("HEAD_SHA", HEAD_SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", GITHUB_REPOSITORY)
    monkeypatch.setattr(module, "_execute", execute)
    monkeypatch.setattr(module, "_pause", (pauses if pauses is not None else []).append)
    monkeypatch.setattr(module, "_now", lambda: NOW)
