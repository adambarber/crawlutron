"""Behavioral tests for scripts/coverage_gate.py: the CI floor door reads, never re-runs.

Each test names the mutant it kills. The door's whole value is that the number it
refuses on is the one the CI battery measured and the coverage job combined.
"""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace

import coverage
import pytest

from scripts import coverage_gate
from tests._ci_contract import COVERAGE_FLOOR_DOORS
from tests._coverage_contract import run_coverage_probe
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._coverage_floors import OVERALL_FLOOR

_FAR_FUTURE = 10**12


class _StubCoverage:
    """The one measurement the coverage job combined: a total, with no pytest in sight."""

    def __init__(self, total: float) -> None:
        self.total = total

    def load(self) -> None:
        return None

    def report(self, **kwargs: object) -> float:
        assert kwargs.get("ignore_errors") is True, "the door must tolerate unreadable files"
        return self.total

    def get_data(self) -> SimpleNamespace:
        return SimpleNamespace(measured_files=lambda: ())


def _door(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    total: float,
    newest_tracked: float | None,
    roots: tuple[Path, ...] = (),
) -> int:
    """Run the door against a stub measurement and a declared newest tracked file."""
    (tmp_path / coverage_gate.DATA_FILE).write_text("stub", encoding="utf-8")
    monkeypatch.setattr(coverage_gate, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(coverage_gate, "newest_tracked_mtime", lambda: newest_tracked)
    monkeypatch.setattr(coverage_gate, "coverage", SimpleNamespace(Coverage=lambda **_: _StubCoverage(total)))
    monkeypatch.setattr(coverage_gate, "member_src_roots", lambda: roots)
    return coverage_gate.main()


def test_a_missing_measurement_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the no-data-passes mutant: an absent .coverage must fail, not exit 0."""
    monkeypatch.setattr(coverage_gate, "REPO_ROOT", tmp_path)
    assert coverage_gate.main() == 1


def test_a_total_below_the_floor_fails_the_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the lowered-floor mutant: one point under the artifact's floor reds."""
    assert _door(monkeypatch, tmp_path, OVERALL_FLOOR - 1.0, None) == 1


def test_a_total_on_the_floor_clears_the_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The boundary in the other direction: the floor itself is a pass."""
    assert _door(monkeypatch, tmp_path, OVERALL_FLOOR, None) == 0


def test_data_older_than_a_tracked_file_is_stale(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the stale-data mutant: a measurement predating an edit cannot speak for it."""
    assert _door(monkeypatch, tmp_path, 99.0, _FAR_FUTURE) == 1


def test_a_partial_measurement_is_refused_as_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the partial-data mutant: a battery killed mid-run cannot read as a coverage drop."""
    root = tmp_path / "core" / "src"
    root.mkdir(parents=True)
    assert _door(monkeypatch, tmp_path, 99.0, None, (root,)) == 1


def test_data_newer_than_every_tracked_file_is_current(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the always-refuse mutant: fresh data must pass."""
    assert _door(monkeypatch, tmp_path, 99.0, 0.0) == 0


def test_the_door_reads_its_floor_from_the_json_artifact() -> None:
    """Kills the hardcoded-floor mutant: the number is the artifact's, declared once."""
    source = (REPO_ROOT / "scripts" / "coverage_gate.py").read_text(encoding="utf-8")
    assert "OVERALL_FLOOR" in source
    assert f"--cov-fail-under={OVERALL_FLOOR:g}" not in source, "the door must not restate the floor"


def test_measured_total_omits_own_code_roots_so_the_floor_surface_stays_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant: folding utils/scripts into the overall floor measurement."""
    (tmp_path / "pyproject.toml").write_text("[tool.coverage.run]\nrelative_files = true\n", encoding="utf-8")
    (tmp_path / "package").mkdir()
    (tmp_path / "package" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "package" / "mod.py").write_text("A = 1\nB = 2\n", encoding="utf-8")
    (tmp_path / "utils").mkdir()
    (tmp_path / "utils" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "utils" / "mod.py").write_text(
        "def skipped():\n    return 1\n\nVALUE = 1\n", encoding="utf-8"
    )
    data = tmp_path / ".coverage"
    run_coverage_probe(tmp_path, "import package.mod\nimport utils.mod\n", data_file=data)
    monkeypatch.chdir(tmp_path)
    cov = coverage.Coverage(config_file=True, data_file=str(data))
    cov.load()
    measured = coverage_gate.measured_total(cov)
    assert measured == 100.0
    without_omit = cov.report(file=io.StringIO(), ignore_errors=True, omit=None)
    assert without_omit < measured


def test_staleness_reason_names_the_measurement(tmp_path: Path) -> None:
    """A stale measurement names what invalidated it, so the fix is obvious."""
    data = tmp_path / coverage_gate.DATA_FILE
    data.write_text("stub", encoding="utf-8")
    reason = coverage_gate.staleness_reason(data, data.stat().st_mtime + 1.0)
    assert reason is not None
    assert "measurement" in reason
    assert coverage_gate.staleness_reason(data, None) is None


def test_every_roster_door_is_a_real_module() -> None:
    """A roster entry that names no module would make the CI guard vacuous."""
    for door in COVERAGE_FLOOR_DOORS:
        assert importlib.util.find_spec(door) is not None, door
