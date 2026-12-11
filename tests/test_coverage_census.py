"""Behavioral tests for scripts/coverage_census.py: the coverage job's data census.

Each test names the mutant it kills. The census's value is that the files
combine measures are exactly the files the workflow promised to download.
"""

from __future__ import annotations

import runpy
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from scripts import coverage_census
from tests._walk_primitives import read_file_text
from tests.config._workflow_rules import DOWNLOAD_GUARDS

_ALWAYS = "${{ always() }}"
_REAL = "${{ always() && needs.real-pbkdf2.result != 'skipped' }}"
_BROWSER = "${{ always() && needs.test-browser.result != 'skipped' }}"
_RUNNING = {"real-pbkdf2": "success", "test-browser": "success"}
_IDLE = {"real-pbkdf2": "skipped", "test-browser": "skipped"}
_DOWNLOADS = {
    "coverage-data-battery-*": _ALWAYS,
    "coverage-data-real-pbkdf2": _REAL,
    "coverage-data-test-browser": _BROWSER,
}
_SHARDS = ("1", "2", "3", "4")
_BATTERY = (".coverage.battery-1", ".coverage.battery-2", ".coverage.battery-3", ".coverage.battery-4")
_COMPLETE = (*_BATTERY, ".coverage.real-pbkdf2", ".coverage.test-browser")


def _promised(
    downloads: Mapping[str, str] = _DOWNLOADS,
    shards: Sequence[str] = _SHARDS,
    decisions: Mapping[str, str] = _RUNNING,
) -> tuple[tuple[str, ...], list[str]]:
    """The promised file names and the refusals for one declared download set."""
    return coverage_census.promised_files(downloads, shards, decisions)


def _main(
    root: Path,
    names: Sequence[str],
    capsys: pytest.CaptureFixture[str],
    *,
    real_pbkdf2: str = "success",
    test_browser: str = "success",
) -> tuple[int, str, str]:
    """Run the door over a planted data dir and the live ci.yml; return status and streams."""
    for name in names:
        (root / name).write_text("stub", encoding="utf-8")
    status = coverage_census.main(
        [
            "--real-pbkdf2",
            real_pbkdf2,
            "--test-browser",
            test_browser,
            "--data-dir",
            str(root),
        ]
    )
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def test_a_complete_download_set_is_quiet() -> None:
    """The happy path: every admitted download's file is promised, and nothing else."""
    promised, refusals = _promised()
    assert refusals == []
    assert promised == _COMPLETE
    assert coverage_census.file_refusals(promised, _COMPLETE) == []


def test_a_missing_battery_shard_is_refused_by_name() -> None:
    """Kills the glob-whatever-arrived mutant: a lost shard silently leaves the denominator."""
    present = tuple(name for name in _COMPLETE if name != ".coverage.battery-3")
    assert coverage_census.file_refusals(_COMPLETE, present) == ["missing coverage data .coverage.battery-3"]


def test_an_unpromised_data_file_is_refused_by_name() -> None:
    """Kills the ignore-extras mutant: a fifth shard is data no download guard admits."""
    assert coverage_census.file_refusals(_COMPLETE, (*_COMPLETE, ".coverage.battery-5")) == [
        "unexpected coverage data .coverage.battery-5 (no download guard admits it)"
    ]


def test_a_merged_duplicate_shard_reads_as_the_missing_name() -> None:
    """merge-multiple erases a colliding name: the count shrinks and only the names show it."""
    present = (*_BATTERY[:3], ".coverage.real-pbkdf2", ".coverage.test-browser")
    assert len(present) == len(_COMPLETE) - 1
    assert coverage_census.file_refusals(_COMPLETE, present) == ["missing coverage data .coverage.battery-4"]


def test_a_count_preserving_swap_still_reds() -> None:
    """Kills the count-only mutant: six files, one name wrong, would pass a length check."""
    present = (
        ".coverage.battery-1",
        ".coverage.battery-2",
        ".coverage.battery-3",
        ".coverage.battery-5",
        ".coverage.real-pbkdf2",
        ".coverage.test-browser",
    )
    assert len(present) == len(_COMPLETE)
    assert coverage_census.file_refusals(_COMPLETE, present) == [
        "missing coverage data .coverage.battery-4",
        "unexpected coverage data .coverage.battery-5 (no download guard admits it)",
    ]


def test_an_unknown_guard_is_refused_by_name() -> None:
    """The ci_floor collision: a reworded guard refuses, naming the string it cannot read."""
    guard = "${{ always() && needs.test-browser.result == 'success' }}"
    promised, refusals = _promised({**_DOWNLOADS, "coverage-data-test-browser": guard})
    assert promised == (*_BATTERY, ".coverage.real-pbkdf2")
    assert len(refusals) == 1
    assert "unknown guard" in refusals[0]
    assert guard in refusals[0]
    assert "coverage-data-test-browser" in refusals[0]


def test_an_unknown_coverage_artifact_is_refused_by_name() -> None:
    """A new coverage artifact has no COVERAGE_FILE rule: refuse rather than hope."""
    promised, refusals = _promised({**_DOWNLOADS, "coverage-data-overnight": _ALWAYS})
    assert promised == _COMPLETE
    assert len(refusals) == 1
    assert "unknown coverage artifact 'coverage-data-overnight'" in refusals[0]


def test_a_stale_vocabulary_row_is_refused() -> None:
    """The other drift direction: a row the workflow no longer downloads must not rot silently."""
    downloads = {name: guard for name, guard in _DOWNLOADS.items() if name != "coverage-data-test-browser"}
    promised, refusals = _promised(downloads)
    assert promised == (*_BATTERY, ".coverage.real-pbkdf2")
    assert len(refusals) == 1
    assert "stale census vocabulary 'coverage-data-test-browser'" in refusals[0]


def test_a_skipped_surface_is_not_promised() -> None:
    """Both sides of the conditional boundary: an idle job promises nothing, a run one does."""
    promised, refusals = _promised(decisions=_IDLE)
    assert refusals == []
    assert promised == _BATTERY
    assert coverage_census.file_refusals(promised, _BATTERY) == []
    assert coverage_census.file_refusals(promised, _COMPLETE) == [
        "unexpected coverage data .coverage.real-pbkdf2 (no download guard admits it)",
        "unexpected coverage data .coverage.test-browser (no download guard admits it)",
    ]


def test_the_journal_beside_a_data_file_is_not_data(tmp_path: Path) -> None:
    """Combine filters -journal files itself; the census judges exactly what it reads."""
    for name in (".coverage.battery-1-journal", ".coverage.battery-1"):
        (tmp_path / name).write_text("stub", encoding="utf-8")
    assert coverage_census.present_files(tmp_path) == (".coverage.battery-1",)


@pytest.mark.parametrize("declared", [[1, 2, 3, 3], [1, 2, 4], []], ids=["duplicate", "gap", "empty"])
def test_a_shard_matrix_that_is_not_1_to_n_is_refused(declared: list[int]) -> None:
    """A duplicate or gap splits the .coverage names from the run count."""
    document = {"jobs": {"battery": {"strategy": {"matrix": {"shard": declared}}}}}
    with pytest.raises(ValueError, match="shard"):
        coverage_census.battery_shards(document)


def test_a_document_without_the_battery_matrix_is_refused() -> None:
    """A missing declaration is a named refusal, never a KeyError traceback."""
    with pytest.raises(ValueError, match="no mapping"):
        coverage_census.battery_shards({"jobs": {}})


def test_a_document_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    """A YAML list where a workflow belongs refuses by name."""
    path = tmp_path / "ci.yml"
    path.write_text("- not a workflow\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a workflow mapping"):
        coverage_census.read_document(path)


def test_a_download_without_a_guard_is_unconditional() -> None:
    """An absent `if` runs always; the census says so explicitly instead of keying on ''."""
    document = {
        "jobs": {
            "coverage": {
                "steps": [
                    {"run": ".venv/bin/python -m coverage combine"},
                    {"uses": "actions/download-artifact@0", "with": {"name": "coverage-data-battery-*"}},
                ]
            }
        }
    }
    assert coverage_census.coverage_downloads(document) == {"coverage-data-battery-*": _ALWAYS}


def test_a_download_without_inputs_is_not_a_coverage_download() -> None:
    """A download-artifact step with no `with:` names no artifact, so it is skipped."""
    document = {
        "jobs": {
            "coverage": {
                "steps": [
                    {"run": ".venv/bin/python -m coverage combine"},
                    {"uses": "actions/download-artifact@0"},
                ]
            }
        }
    }
    with pytest.raises(ValueError, match="downloads no coverage data"):
        coverage_census.coverage_downloads(document)


def test_a_combining_job_without_coverage_downloads_is_refused() -> None:
    """A combine step over no coverage downloads has nothing to census: refuse."""
    document = {"jobs": {"coverage": {"steps": [{"run": ".venv/bin/python -m coverage combine"}]}}}
    with pytest.raises(ValueError, match="downloads no coverage data"):
        coverage_census.coverage_downloads(document)


def test_a_job_that_is_not_a_mapping_is_skipped_not_crashed() -> None:
    """Hostile YAML: a job given as a string is not a job, and no combine is invented from it."""
    document = {"jobs": {"changes": "not-a-job"}}
    with pytest.raises(ValueError, match="no CI job combines coverage data"):
        coverage_census.coverage_downloads(document)


def test_the_census_reads_the_guards_the_contract_declares() -> None:
    """One fact, two declarations: the census's ci.yml parse equals the config contract table."""
    declared = {name: guard for name, guard in DOWNLOAD_GUARDS.items() if name.startswith("coverage-data-")}
    assert coverage_census.coverage_downloads(coverage_census.read_document()) == declared


def test_the_vocabulary_decides_every_declared_guard() -> None:
    """A guard the vocabulary does not know would refuse at runtime; catch it in the battery."""
    _promised_names, refusals = coverage_census.promised_files(
        coverage_census.coverage_downloads(coverage_census.read_document()),
        ("1",),
        {"real-pbkdf2": "success", "test-browser": "success"},
    )
    assert refusals == []


def test_the_census_shards_are_the_battery_matrix() -> None:
    """Two derivations of one fact: the raw YAML read equals the typed workflow model."""
    from tests.workflows._model import workflow

    battery = workflow("ci").jobs["battery"]
    assert battery.strategy is not None
    declared = battery.strategy.matrix["shard"]
    assert isinstance(declared, list)
    assert coverage_census.battery_shards(coverage_census.read_document()) == tuple(str(s) for s in declared)


def test_main_is_quiet_on_the_workflows_own_promise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """End to end over the real ci.yml: the vocabulary must decide every live guard."""
    status, out, err = _main(tmp_path, _COMPLETE, capsys)
    assert (status, err) == (0, "")
    assert "match" in out


def test_the_module_entry_point_exits_with_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`python -m scripts.coverage_census` is the CI invocation.

    The promised data set must exit 0; the refusal verdict (exit 1) is pinned by
    the sibling tests, not here.
    """
    for name in _COMPLETE:
        (tmp_path / name).write_text("stub", encoding="utf-8")
    argv = [
        "coverage_census",
        "--real-pbkdf2",
        "success",
        "--test-browser",
        "success",
        "--data-dir",
        str(tmp_path),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    module = coverage_census.__file__
    assert module is not None
    with pytest.raises(SystemExit) as raised:
        runpy.run_path(module, run_name="__main__")
    assert raised.value.code == 0


def test_main_refuses_a_missing_shard_in_its_own_voice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The verdict is the census's own, never a combine traceback or a floor message."""
    names = tuple(name for name in _COMPLETE if name != ".coverage.battery-3")
    status, _out, err = _main(tmp_path, names, capsys)
    assert status == 1
    assert "coverage census: missing coverage data .coverage.battery-3" in err
    for foreign in ("Traceback", "coverage gate:", "coverage floor:"):
        assert foreign not in err


def test_main_refuses_a_reworded_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ci.yml reworded under the census refuses by name, not by traceback."""
    guard = "${{ always() && needs.test-browser.result == 'success' }}"
    source = read_file_text(coverage_census.CI_WORKFLOW)
    assert _BROWSER in source
    reworded = tmp_path / "ci.yml"
    reworded.write_text(source.replace(_BROWSER, guard), encoding="utf-8")
    monkeypatch.setattr(coverage_census, "CI_WORKFLOW", reworded)
    status, _out, err = _main(tmp_path, _COMPLETE, capsys)
    assert status == 1
    assert "unknown guard" in err
    assert guard in err


def test_main_refuses_a_workflow_that_never_combines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workflow whose combine step vanished cannot census a file set: refuse, not pass."""
    hollow = tmp_path / "ci.yml"
    hollow.write_text(
        "jobs:\n  battery:\n    strategy:\n      matrix:\n        shard: [1]\n", encoding="utf-8"
    )
    monkeypatch.setattr(coverage_census, "CI_WORKFLOW", hollow)
    status, _out, err = _main(tmp_path, _COMPLETE, capsys)
    assert status == 1
    assert "no CI job combines coverage data" in err
