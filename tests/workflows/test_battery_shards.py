"""The battery's shard split: order-independent, contiguous, and fed by a fresh durations file."""

from __future__ import annotations

import configparser
import json
from pathlib import Path

import pytest

from scripts.executables import BASH, require_executable
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.workflows._model import parse_document

CI_PATH = REPO_ROOT / ".github/workflows/ci.yml"
ACTION_PATH = REPO_ROOT / ".github/actions/run-tests/action.yml"
DURATIONS_PATH = REPO_ROOT / ".test_durations"
PYTEST_INI = REPO_ROOT / "pytest.ini"

# Down-only pin. To move it: refresh with --clean-durations and lower it in the same commit.
DURATIONS_FLOOR = 10960

# Files the marker selection never collects (browser/slow/helper modules). Down-only.
UNMEASURED_FILE_BUDGET = 3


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


def _door_argv(tmp_path: Path, *, shard: str, splits: str, browser: bool) -> list[str]:
    """The effective pytest argv the door's Run pytest step executes, via stub binaries."""
    step = next(step for step in _document(ACTION_PATH)["runs"]["steps"] if step.get("name") == "Run pytest")
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    python.chmod(0o755)
    xvfb = tmp_path / "bin" / "xvfb-run"
    xvfb.parent.mkdir()
    xvfb.write_text('#!/bin/bash\nshift\nexec "$@"\n', encoding="utf-8")
    xvfb.chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{tmp_path / 'bin'}:/bin:/usr/bin",
        "GITHUB_OUTPUT": str(output),
        "MARKER": "not (browser or slow or real_pbkdf2)",
        "BROWSER": "true" if browser else "false",
        "SHARD": shard,
        "SPLITS": splits,
    }
    script = str(step["run"]).replace("${{ github.job }}", "battery")
    completed = run_cmd(
        [require_executable(BASH), "-e", "-c", script],
        cwd=tmp_path,
        env=env,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.split()


@pytest.mark.parametrize("browser", [False, True])
def test_the_door_passes_the_shard_to_the_effective_invocation(tmp_path: Path, browser: bool) -> None:
    """Shard 3 is the decoy: a hardcoded --group 1 would red it."""
    argv = _door_argv(tmp_path, shard="3", splits="4", browser=browser)
    assert argv[argv.index("--splits") + 1] == "4"
    assert argv[argv.index("--group") + 1] == "3"
    assert argv[argv.index("--splitting-algorithm") + 1] == "least_duration"


def test_the_door_runs_the_whole_selection_when_unsharded(tmp_path: Path) -> None:
    """The single-suite jobs (real PBKDF2, browser on main) pass no shard inputs."""
    argv = _door_argv(tmp_path, shard="", splits="", browser=False)
    assert "--splits" not in argv and "--group" not in argv


def _durations() -> dict[str, float]:
    data = json.loads(read_file_text(DURATIONS_PATH))
    assert isinstance(data, dict) and data, "the durations file must be a non-empty mapping"
    return {str(key): float(value) for key, value in data.items()}


def _testpaths() -> list[Path]:
    parser = configparser.ConfigParser()
    parser.read(PYTEST_INI)
    return [REPO_ROOT / entry for entry in parser["pytest"]["testpaths"].split()]


def test_every_test_file_has_a_duration_entry() -> None:
    """A new file with no entry runs at the average duration, silently unbalancing shards."""
    measured = {nodeid.split("::", 1)[0] for nodeid in _durations()}
    test_files = {
        path.relative_to(REPO_ROOT).as_posix()
        for root in _testpaths()
        for path in discovered_files(root, "test_*.py")
    }
    unmeasured = sorted(test_files - measured)
    assert len(unmeasured) <= UNMEASURED_FILE_BUDGET, (
        "refresh at the branch tip with "
        f"`.venv/bin/python -m pytest --store-durations --clean-durations`: {unmeasured}"
    )


def test_no_duration_entry_names_a_deleted_test_file() -> None:
    """Dead entries can only come from tests that no longer exist."""
    files = {nodeid.split("::", 1)[0] for nodeid in _durations()}
    dead = sorted(name for name in files if not (REPO_ROOT / name).is_file())
    assert not dead, f"prune with --clean-durations: {dead}"


def test_the_durations_file_never_shrinks_below_its_pin() -> None:
    """The pin is lowered deliberately when a refresh legitimately drops entries."""
    assert len(_durations()) >= DURATIONS_FLOOR
