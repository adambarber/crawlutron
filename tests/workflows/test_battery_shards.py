"""The battery's shard split: order-independent and contiguous."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.executables import BASH, require_executable
from scripts.walk_primitives import read_file_text
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.workflows._model import parse_document

CI_PATH = REPO_ROOT / ".github/workflows/ci.yml"
ACTION_PATH = REPO_ROOT / ".github/actions/run-tests/action.yml"


def _document(path):
    document, _ = parse_document(path)
    assert isinstance(document, dict)
    return document


def test_the_battery_shards_use_the_order_independent_split() -> None:
    """pytest-split's default chunks the RANDOMIZED order: shards overlap and miss.

    Measured: default 12178 slots (dupes+gaps); least_duration 4x2740 disjoint, stable.
    """
    battery = _document(CI_PATH)["jobs"]["battery"]
    strategy = battery["strategy"]
    assert strategy["fail-fast"] is False
    shards = strategy["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1)), f"shards must be 1..N with no gap: {shards}"
    door = next(step for step in battery["steps"] if "run-tests" in str(step.get("uses") or ""))
    assert door["with"]["shard"] == "${{ matrix.shard }}"
    assert door["with"]["splits"] == "${{ strategy.job-total }}"
    assert door["with"]["collect_out"] == "collected-ids.txt"


def _door_calls(
    tmp_path: Path, *, shard: str, splits: str, collect_out: str, browser: bool = False
) -> list[list[str]]:
    """Every pytest invocation the door's Run pytest step makes, from a stub that logs its argv."""
    step = next(step for step in _document(ACTION_PATH)["runs"]["steps"] if step.get("name") == "Run pytest")
    log = tmp_path / "calls.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    log_line = f'printf "ARG:%s\\n" "$@" >> "{log}"\nprintf "END\\n" >> "{log}"\n'
    python.write_text(f"#!/bin/sh\n{log_line}", encoding="utf-8")
    python.chmod(0o755)
    xvfb = bin_dir / "xvfb-run"
    xvfb.write_text('#!/bin/bash\nshift\nexec "$@"\n', encoding="utf-8")
    xvfb.chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/bin:/usr/bin",
        "GITHUB_OUTPUT": str(output),
        "MARKER": "not (browser or slow or real_pbkdf2)",
        "BROWSER": "true" if browser else "false",
        "SHARD": shard,
        "SPLITS": splits,
        "COLLECT_OUT": collect_out,
    }
    script = str(step["run"]).replace("${{ github.job }}", "battery")
    completed = run_cmd([require_executable(BASH), "-e", "-c", script], cwd=tmp_path, env=env)
    assert completed.returncode == 0, completed.stderr
    calls: list[list[str]] = []
    current: list[str] = []
    for line in read_file_text(log).splitlines() if log.exists() else []:
        if line == "END":
            calls.append(current)
            current = []
        else:
            current.append(line.removeprefix("ARG:"))
    return calls


def _kinds(calls: list[list[str]]) -> list[str]:
    return ["collect" if "--collect-only" in call else "run" for call in calls]


@pytest.mark.parametrize("browser", [False, True])
def test_the_first_shard_collects_the_selection_before_running(tmp_path: Path, browser: bool) -> None:
    """Shard 1 collects the whole selection first, so every shard's union is known."""
    calls = _door_calls(tmp_path, shard="1", splits="4", collect_out="collected-ids.txt", browser=browser)
    assert _kinds(calls) == ["collect", "run"]
    collect = calls[0]
    assert collect[:2] == ["-m", "pytest"]
    assert collect[collect.index("--collect-only") - 1] == "not (browser or slow or real_pbkdf2)"
    assert collect[collect.index("--collect-only") + 1] == "-q"
    run = calls[1]
    assert run[run.index("--splits") + 1] == "4"
    assert run[run.index("--group") + 1] == "1"
    assert run[run.index("--splitting-algorithm") + 1] == "least_duration"


@pytest.mark.parametrize(("shard", "collect_out"), [("3", "collected-ids.txt"), ("", "")])
def test_only_the_first_shard_collects(tmp_path: Path, shard: str, collect_out: str) -> None:
    """A later shard and an unsharded run never write the inventory; shard 1 alone does."""
    calls = _door_calls(tmp_path, shard=shard, splits="4", collect_out=collect_out)
    assert calls
    assert "--collect-only" not in [token for call in calls for token in call]


def test_an_unwired_inventory_collects_nothing(tmp_path: Path) -> None:
    """With no COLLECT_OUT wired, shard 1 collects nothing: the guard is the variable."""
    calls = _door_calls(tmp_path, shard="1", splits="4", collect_out="")
    assert calls
    assert _kinds(calls) == ["run"]
