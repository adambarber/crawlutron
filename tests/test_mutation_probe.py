"""The weekly mutation probe: derived scope, staged layout, and a pinned score floor."""

from __future__ import annotations

import json
import shutil
import sys
import types
from pathlib import Path

import pytest

import scripts.mutation_probe as probe
from scripts.walk_primitives import read_file_text
from tests._mutation_probe_support import _STATS, _member, _shard, _staged, _workspace
from tests.workflows._model import workflow
from utils.paths import REPO_ROOT

_MEASURED_SOURCE_LINES = 1844
_MEASURED_WALL_SECONDS = 107.0
_MINIMUM_TIMEOUT_HEADROOM = 4.0


@pytest.mark.parametrize(
    ("sizes", "expected"),
    [
        ({"alpha": 40, "beta": 4}, "packages/beta"),
        ({"alpha": 40, "beta": 4, "gamma": 1}, "packages/gamma"),
    ],
)
def test_the_scope_is_the_smallest_member_that_owns_a_test_home(
    tmp_path: Path, sizes: dict[str, int], expected: str
) -> None:
    root = _workspace(tmp_path / "repo")
    for name, lines in sizes.items():
        _member(root, name, lines=lines)
    assert probe.mutation_scope(root) == (expected, f"{expected}/src", f"{expected}/tests")


def test_a_member_without_its_own_tests_is_not_a_candidate(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "repo")
    _member(root, "alpha", lines=40)
    _member(root, "tiny", lines=1, tests=False)
    assert probe.mutation_scope(root)[0] == "packages/alpha"


def test_a_workspace_with_no_eligible_member_is_refused_by_name(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "repo")
    with pytest.raises(ValueError) as caught:
        probe.mutation_scope(root)
    assert "src/" in str(caught.value) and "tests/" in str(caught.value), str(caught.value)


def test_the_score_floor_is_a_pinned_constant() -> None:
    """The floor is the standing bar: a change to it is a reviewed change here."""
    assert probe.SCORE_FLOOR == 50.0


def test_the_score_counts_only_the_mutants_the_selection_can_see() -> None:
    assert probe.considered_mutants({"total": 100, "no_tests": 10, "skipped": 0, "killed": 45}) == 90


def test_stats_describing_no_testable_mutant_are_refused() -> None:
    with pytest.raises(ValueError) as caught:
        probe.score({"total": 10, "no_tests": 10, "skipped": 0, "killed": 0})
    assert "no testable mutant" in str(caught.value)


def test_staging_overlays_the_scope_as_src_and_names_it_in_the_config(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "repo")
    _member(root, "beta", lines=4)
    staging = probe.stage(root, probe.mutation_scope(root))
    try:
        assert (staging / "src" / "beta" / "__init__.py").is_file(), "the scope was not overlaid as src/"
        assert (staging / "packages" / "beta" / "pyproject.toml").is_file(), "the mirror lost a member"
        manifest = read_file_text(staging / "pyproject.toml")
        assert 'source_paths = ["src"]' in manifest, manifest
        assert '"packages/beta/tests"' in manifest, manifest
        assert '"packages/"' in manifest, "the selected tests' repository-shape reads need the mirror"
        ini = read_file_text(staging / "pytest.ini")
        assert "testpaths = packages/beta/tests" in ini, ini
        assert "addopts = -q" in ini, "the staged ini retypes the root's pytest settings"
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def test_staged_pytest_ini_drops_xdist_parallelism_but_keeps_marker_filter(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "repo")
    (root / "pytest.ini").write_text(
        '[pytest]\naddopts = --strict-markers -m "not (browser or slow or real_pbkdf2)"'
        " -n 8 --dist worksteal --numprocesses 4 --numprocesses=2\n"
        "filterwarnings = error\ntimeout = 120\n",
        encoding="utf-8",
    )
    _member(root, "beta", lines=4)
    staging = probe.stage(root, probe.mutation_scope(root))
    try:
        ini = read_file_text(staging / "pytest.ini")
        addopts = ini.split("addopts =", 1)[1].splitlines()[0]
        assert "-n" not in addopts, ini
        assert "--dist" not in addopts, ini
        assert "--numprocesses" not in addopts, ini
        assert "not (browser or slow or real_pbkdf2)" in ini, ini
        assert "--strict-markers" in ini, ini
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def test_a_manifest_that_already_declares_mutmut_is_refused(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "repo")
    _member(root, "beta", lines=4)
    manifest = root / "pyproject.toml"
    manifest.write_text(read_file_text(manifest) + '\n[tool.mutmut]\nsource_paths = ["."]\n')
    with pytest.raises(ValueError) as caught:
        probe.stage(root, probe.mutation_scope(root))
    assert "already declares [tool.mutmut]" in str(caught.value)


@pytest.mark.parametrize(
    ("killed", "code", "message"),
    [
        (49, 1, "49.00 is below the floor 50.00"),
        (50, 0, "mutation score 50.00: 50 killed of 100 considered"),
    ],
)
def test_the_verdict_is_the_floor_comparison(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    killed: int,
    code: int,
    message: str,
) -> None:
    staged = _staged(tmp_path, monkeypatch)
    assert staged.is_dir()
    monkeypatch.setattr(probe, "_stats", lambda _staging: {**_STATS, "killed": killed})
    assert probe.main([]) == code
    captured = capsys.readouterr()
    assert message in captured.out + captured.err, captured


def test_a_failed_mutmut_run_never_reports_a_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(_staging: Path) -> None:
        raise SystemExit(2)

    staged = _staged(tmp_path, monkeypatch)
    assert staged.is_dir()
    monkeypatch.setattr(probe, "run_scope", refuse)
    assert probe.main([]) == 1
    error = capsys.readouterr().err
    assert "mutmut run failed: 2; no score was measured" in error, error


def test_a_failed_stats_export_never_reports_a_score(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = FileNotFoundError("mutmut wrote no stats file")

    def refuse(_staging: Path) -> dict[str, object]:
        raise missing

    staged = _staged(tmp_path, monkeypatch)
    assert staged.is_dir()
    monkeypatch.setattr(probe, "_stats", refuse)
    assert probe.main([]) == 1
    error = capsys.readouterr().err
    assert "mutmut stats export failed: mutmut wrote no stats file; no score was measured" in error, error


@pytest.mark.parametrize(
    ("malformed", "needle"),
    [
        ({}, "mutation stats carry no integer 'total'"),
        ({"total": 10, "no_tests": 0, "skipped": 0}, "mutation stats carry no integer 'killed'"),
    ],
)
def test_malformed_stats_never_report_a_score(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    malformed: dict[str, object],
    needle: str,
) -> None:
    def returns_malformed(_staging: Path) -> dict[str, object]:
        return malformed

    staged = _staged(tmp_path, monkeypatch)
    assert staged.is_dir()
    monkeypatch.setattr(probe, "_stats", returns_malformed)
    assert probe.main([]) == 1
    error = capsys.readouterr().err
    assert f"mutmut stats rejected: {needle}" in error, error
    assert "no score was measured" in error, error


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--shard-index", "-1", "--shard-count", "4"], "shard index -1 is outside 1..4"),
        (["--shard-index", "0", "--shard-count", "4"], "shard index 0 is outside 1..4"),
        (["--shard-index", "5", "--shard-count", "4"], "shard index 5 is outside 1..4"),
        (["--shard-index", "1", "--shard-count", "0"], "shard count must be a positive integer, got 0"),
        (["--shard-index", "1", "--shard-count", "-2"], "shard count must be a positive integer, got -2"),
        (["--shard-index", "foo", "--shard-count", "4"], "--shard-index must be an integer, got 'foo'"),
        (["--shard-index", "1", "--shard-count", "bar"], "--shard-count must be an integer, got 'bar'"),
        (["--shard-index", "1.5", "--shard-count", "4"], "--shard-index must be an integer, got '1.5'"),
    ],
)
def test_invalid_shard_cli_args_fail_cleanly(
    capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    """named mutant: uncaught shard validation -> traceback instead of refusal."""
    assert probe.main(argv) == 1
    captured = capsys.readouterr()
    assert "mutation probe failed:" in captured.err
    assert message in captured.err
    assert "no score was measured" in captured.err
    assert "Traceback" not in captured.err
    assert "mutation score" not in captured.out
    assert "mutation score" not in captured.err


@pytest.mark.parametrize(("measured", "code"), [(100.0, 0), (49.0, 1), (50.0, 0)])
def test_the_floor_comparison_is_numeric_not_lexical(
    measured: float,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert probe._verdict(measured) == code
    if code == 1:
        assert f"{measured:.2f} is below the floor {probe.SCORE_FLOOR:.2f}" in capsys.readouterr().err
    monkeypatch.setattr(probe, "SCORE_FLOOR", 10.0)
    assert probe._verdict(9.0) == 1
    assert "9.00 is below the floor 10.00" in capsys.readouterr().err


def test_the_derived_scope_fits_inside_the_workflow_timeout() -> None:
    job = workflow("weekly").jobs["mutation-probe"]
    timeout_minutes = job.timeout_minutes
    assert timeout_minutes is not None
    _member, source, _tests = probe.mutation_scope(REPO_ROOT)
    files = probe.mutation_source_files(REPO_ROOT, probe.mutation_scope(REPO_ROOT))
    from scripts.walk_primitives import read_file_text

    shard_lines = max(
        sum(len(read_file_text(path).splitlines()) for path in probe.partition_source_files(files, index, 4))
        for index in range(1, 5)
    )
    estimated_seconds = _MEASURED_WALL_SECONDS * shard_lines / _MEASURED_SOURCE_LINES
    assert estimated_seconds * _MINIMUM_TIMEOUT_HEADROOM <= timeout_minutes * 60, (
        f"{source} shard has {shard_lines} source lines: estimated {estimated_seconds:.0f}s leaves no "
        f"{_MINIMUM_TIMEOUT_HEADROOM:.0f}x headroom under {timeout_minutes} minutes"
    )


def _fake_mutmut(monkeypatch: pytest.MonkeyPatch, climain: object) -> None:
    fake_main = types.ModuleType("mutmut.__main__")
    fake_main.climain = climain  # type: ignore[attr-defined]
    fake_main.__dict__["climain"] = climain
    fake_pkg = types.ModuleType("mutmut")
    fake_pkg.__main__ = fake_main  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mutmut", fake_pkg)
    monkeypatch.setitem(sys.modules, "mutmut.__main__", fake_main)


def test_stage_with_shard_limits_mutation_to_the_selected_files(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "repo")
    _member(root, "beta", lines=4)
    staging = probe.stage(root, probe.mutation_scope(root), shard_index=1, shard_count=1)
    try:
        manifest = read_file_text(staging / "pyproject.toml")
        assert 'only_mutate = ["src/beta/__init__.py"]' in manifest, manifest
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def test_stage_rejects_mismatched_shard_args(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "repo")
    _member(root, "beta", lines=4)
    with pytest.raises(ValueError) as caught:
        probe.stage(root, probe.mutation_scope(root), shard_index=1)
    assert "shard mode requires both shard_index and shard_count" in str(caught.value)


@pytest.mark.parametrize("argv", [["--shard-index", "1"], ["--shard-count", "2"]])
def test_main_rejects_mismatched_shard_args(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert probe.main(argv) == 1
    err = capsys.readouterr().err
    assert "shard mode requires both --shard-index and --shard-count" in err
    assert "no score was measured" in err


def test_mutmut_cli_runs_in_staging_and_restores_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    before = Path.cwd()
    seen: list[tuple[str, list[str]]] = []

    def fake_climain(argv: list[str]) -> None:
        seen.append((Path.cwd().name, list(argv)))

    _fake_mutmut(monkeypatch, fake_climain)
    probe.mutmut_cli(staging, ["run", "--max-children", "4"])
    assert seen == [("staging", ["run", "--max-children", "4"])]
    assert Path.cwd() == before


def test_run_scope_passes_run_args_and_mutant_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    seen: list[list[str]] = []

    def fake_climain(argv: list[str]) -> None:
        seen.append(list(argv))

    _fake_mutmut(monkeypatch, fake_climain)
    probe.run_scope(staging, ["pkg.x", "pkg.y"])
    assert seen == [["run", "--max-children", "4", "pkg.x", "pkg.y"]]


def test_stats_reads_exported_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging = tmp_path / "staging"
    (staging / "mutants").mkdir(parents=True)
    payload = {"killed": 1, "survived": 0, "total": 1}

    def fake_climain(argv: list[str]) -> None:
        assert list(argv) == list(probe.MUTMUT_STATS_ARGS)
        (staging / "mutants" / "mutmut-cicd-stats.json").write_text(json.dumps(payload), encoding="utf-8")

    _fake_mutmut(monkeypatch, fake_climain)
    assert probe._stats(staging) == payload


def test_stats_refuses_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()

    def fake_climain(_argv: list[str]) -> None:
        return None

    _fake_mutmut(monkeypatch, fake_climain)
    with pytest.raises(FileNotFoundError) as caught:
        probe._stats(staging)
    assert "mutmut wrote no stats file" in str(caught.value)


def test_stats_refuses_non_object_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging = tmp_path / "staging"
    (staging / "mutants").mkdir(parents=True)

    def fake_climain(_argv: list[str]) -> None:
        (staging / "mutants" / "mutmut-cicd-stats.json").write_text("[]", encoding="utf-8")

    _fake_mutmut(monkeypatch, fake_climain)
    with pytest.raises(ValueError) as caught:
        probe._stats(staging)
    assert "stats are not a JSON object" in str(caught.value)


def test_merge_main_accepts_shards_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shard = tmp_path / "shard.json"
    shard.write_text(json.dumps(_shard(1, 1, killed=50, total=100)), encoding="utf-8")
    assert probe._merge_main(["--shards", str(shard), "--shard-count", "1"]) == 0
    assert "mutation score" in capsys.readouterr().out


def test_merge_main_accepts_shards_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shard_dir = tmp_path / "stats"
    shard_dir.mkdir()
    (shard_dir / "1.json").write_text(json.dumps(_shard(1, 1, killed=50, total=100)), encoding="utf-8")
    assert probe._merge_main(["--shards", str(shard_dir), "--shard-count", "1"]) == 0
    assert "mutation score" in capsys.readouterr().out


def test_merge_main_refuses_missing_shards_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert probe._merge_main(["--shards", str(tmp_path / "nope"), "--shard-count", "1"]) == 1
    err = capsys.readouterr().err
    assert "missing shard stats directory" in err


def test_merge_main_accepts_positional_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shard = tmp_path / "shard.json"
    shard.write_text(json.dumps(_shard(1, 1, killed=50, total=100)), encoding="utf-8")
    assert probe._merge_main([str(shard), "--shard-count", "1"]) == 0
    assert "mutation score" in capsys.readouterr().out


def test_merge_main_refuses_missing_positional_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert probe._merge_main([str(tmp_path / "missing.json"), "--shard-count", "1"]) == 1
    err = capsys.readouterr().err
    assert "missing shard stats path" in err


def test_merge_main_refuses_non_object_json_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shard = tmp_path / "shard.json"
    shard.write_text("[]", encoding="utf-8")
    assert probe._merge_main([str(shard), "--shard-count", "1"]) == 1
    err = capsys.readouterr().err
    assert "malformed shard stats" in err
    assert "expected a JSON object" in err
