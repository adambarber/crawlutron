"""Behavioral tests for scripts/coverage_gate.py: the CI floor door reads, never re-runs.

Each test names the mutant it kills. Every row uses real temp git repositories,
real coverage data and os.utime timestamps, never a stub or a sleep.
"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
from pathlib import Path

import coverage
import pytest

from scripts import coverage_gate
from scripts.git_files import tracked_paths
from tests._ci_contract import COVERAGE_FLOOR_DOORS
from tests._coverage_repo import git_output as _git
from tests._coverage_repo import write_text as _write
from tests._subprocess_helpers import run_cmd
from tests.invariants._coverage_floors import OVERALL_FLOOR


def _module_source(executed: int, missing: int) -> str:
    if missing == 0:
        lines = [f"A{i} = {i}" for i in range(executed)]
    else:
        assignments = [f"A{i} = {i}" for i in range(executed - 2)]
        lines = [*assignments, "flag = False", "if flag:", *(f"    M{i} = {i}" for i in range(missing))]
    return "\n".join(lines) + "\n"


def _stand_up(
    root: Path,
    *,
    executed: int = 480,
    missing: int = 19,
    extra_member: bool = False,
    extra_files: dict[str, str] | None = None,
) -> Path:
    root.mkdir(parents=True)
    _write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n\n[tool.coverage.run]\nrelative_files = true\n',
    )
    _write(
        root / "packages/core/pyproject.toml",
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n',
    )
    _write(root / "packages/core/src/sample/__init__.py", "")
    _write(root / "packages/core/src/sample/mod.py", _module_source(executed, missing))
    if extra_member:
        _write(
            root / "packages/extra/pyproject.toml",
            '[project]\nname = "sample-extra"\nversion = "0.6.0"\n',
        )
        _write(root / "packages/extra/src/extra.py", "VALUE = 1\n")
    for relative, text in (extra_files or {}).items():
        _write(root / relative, text)
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Coverage Gate")
    _git(root, "config", "user.email", "gate@example.invalid")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _write_data(root: Path, body: str = "import sample.mod\n") -> None:
    src = root / "packages/core/src"
    probe = root / "_coverage_probe.py"
    probe.write_text(body, encoding="utf-8")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = f"{root}:{src}"
    proc = run_cmd(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            "--data-file",
            str(root / coverage_gate.DATA_FILE),
            str(probe),
        ],
        cwd=root,
        env=environment,
    )
    assert proc.returncode == 0, proc.stderr
    assert (root / coverage_gate.DATA_FILE).is_file()


def _set_times(root: Path, *, data_time: float, tracked_time: float) -> None:
    for relative in tracked_paths(root):
        os.utime(root / relative, (tracked_time, tracked_time))
    data = root / coverage_gate.DATA_FILE
    os.utime(data, (data_time, data_time))


def _run_gate(root: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    capsys.readouterr()
    code = coverage_gate.main(root)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _prepared(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    executed: int,
    missing: int,
    extra_member: bool = False,
    stale: bool = False,
) -> Path:
    repo = _stand_up(root, executed=executed, missing=missing, extra_member=extra_member)
    _write_data(repo)
    if stale:
        _set_times(repo, data_time=1000.0, tracked_time=2000.0)
    else:
        _set_times(repo, data_time=2000.0, tracked_time=1000.0)
    monkeypatch.chdir(repo)
    return repo


def test_a_missing_measurement_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Kills the no-data-passes mutant: an absent .coverage must fail, not exit 0."""
    root = tmp_path / "repo"
    root.mkdir()
    assert _run_gate(root, capsys) == (
        1,
        "",
        "coverage gate: .coverage is missing; the CI coverage job combines it before this door "
        "runs (locally, run the suite with --cov first)\n",
    )


def test_a_total_below_the_floor_is_refused_with_exact_95_20(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the lowered-floor mutant: a real 95.20% measurement is one point under the floor."""
    root = _prepared(tmp_path / "repo", monkeypatch, executed=475, missing=24)
    assert _run_gate(root, capsys) == (
        1,
        "",
        f"coverage gate: total 95.20% is below the {OVERALL_FLOOR:g}% floor\n",
    )


def test_a_total_on_the_floor_clears_with_exact_96_20(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The boundary in the other direction: a real 96.20% measurement is a pass."""
    root = _prepared(tmp_path / "repo", monkeypatch, executed=480, missing=19)
    assert _run_gate(root, capsys) == (
        0,
        f"coverage gate: total 96.20% clears the {OVERALL_FLOOR:g}% floor\n",
        "",
    )


def test_data_older_than_a_tracked_file_is_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the stale-data mutant: a measurement predating an edit cannot speak for it."""
    root = _prepared(tmp_path / "repo", monkeypatch, executed=20, missing=0, stale=True)
    assert _run_gate(root, capsys) == (
        1,
        "",
        "coverage gate: refusing stale coverage data (a tracked file is newer than the measurement); "
        "re-run the measurement\n",
    )


def test_a_partial_measurement_is_refused_as_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the partial-data mutant: a member with no measured file cannot be green."""
    root = _prepared(tmp_path / "repo", monkeypatch, executed=20, missing=0, extra_member=True)
    assert _run_gate(root, capsys) == (
        1,
        "",
        "coverage gate: measurement incomplete (no data for extra); re-run the measurement\n",
    )


def test_data_newer_than_every_tracked_file_is_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the always-refuse mutant: fresh real data at 100.00% must pass."""
    root = _prepared(tmp_path / "repo", monkeypatch, executed=20, missing=0)
    assert _run_gate(root, capsys) == (
        0,
        f"coverage gate: total 100.00% clears the {OVERALL_FLOOR:g}% floor\n",
        "",
    )


def test_measured_total_omits_own_code_roots_so_the_floor_surface_stays_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: folding utils/scripts into the overall floor measurement."""
    root = _stand_up(
        tmp_path / "repo",
        executed=20,
        missing=0,
        extra_files={
            "utils/__init__.py": "",
            "utils/mod.py": "def skipped():\n    return 1\n\nVALUE = 1\n",
        },
    )
    _write_data(root, "import sample.mod\nimport utils.mod\n")
    monkeypatch.chdir(root)
    data = root / coverage_gate.DATA_FILE
    cov = coverage.Coverage(config_file=str(root / "pyproject.toml"), data_file=str(data))
    cov.load()
    measured = coverage_gate.measured_total(cov, root)
    assert measured == 100.0
    without_omit = cov.report(file=io.StringIO(), ignore_errors=True, omit=None)
    assert without_omit < measured


def test_newest_tracked_mtime_reads_the_given_root_and_ignores_untracked(
    tmp_path: Path,
) -> None:
    """Kills mutant: statting the workspace root instead of the caller's repository root."""
    root = _stand_up(tmp_path / "repo", executed=20, missing=0)
    tracked = tracked_paths(root)
    chosen = root / tracked[0]
    for relative in tracked:
        os.utime(root / relative, (1000.0, 1000.0))
    os.utime(chosen, (1500.0, 1500.0))
    untracked = root / "untracked.bin"
    untracked.write_text("x", encoding="utf-8")
    os.utime(untracked, (9000.0, 9000.0))
    assert coverage_gate.newest_tracked_mtime(root) == 1500.0


@pytest.mark.parametrize(
    ("executed", "missing", "expected"),
    [
        (20, 0, (0, f"coverage gate: total 100.00% clears the {OVERALL_FLOOR:g}% floor\n", "")),
        (475, 24, (1, "", f"coverage gate: total 95.20% is below the {OVERALL_FLOOR:g}% floor\n")),
    ],
    ids=["clears", "below-floor"],
)
def test_main_from_foreign_cwd_anchors_relative_measured_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    executed: int,
    missing: int,
    expected: tuple[int, str, str],
) -> None:
    """Kills mutant M-COV-GATE-CWD: report anchors relative measured paths against root."""
    root = _stand_up(tmp_path / "repo", executed=executed, missing=missing)
    _write_data(root)
    _set_times(root, data_time=2000.0, tracked_time=1000.0)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    monkeypatch.chdir(foreign)
    assert _run_gate(root, capsys) == expected


def test_newest_tracked_mtime_is_none_without_tracked_files(tmp_path: Path) -> None:
    """Kills mutant: treating a non-repository with no tracked files as an old timestamp."""
    bare = tmp_path / "bare"
    bare.mkdir()
    assert coverage_gate.newest_tracked_mtime(bare) is None


def test_staleness_reason_names_the_measurement(tmp_path: Path) -> None:
    """A stale measurement names what invalidated it, so the fix is obvious."""
    data = tmp_path / coverage_gate.DATA_FILE
    data.write_text("{}", encoding="utf-8")
    reason = coverage_gate.staleness_reason(data, data.stat().st_mtime + 1.0)
    assert reason == "a tracked file is newer than the measurement"
    assert coverage_gate.staleness_reason(data, None) is None


def test_every_roster_door_is_a_real_module() -> None:
    """A roster entry that names no module would make the CI guard vacuous."""
    for door in COVERAGE_FLOOR_DOORS:
        assert importlib.util.find_spec(door) is not None, door
