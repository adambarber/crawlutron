"""The weekly mutation probe: derived scope, staged layout, and a pinned score floor.

Each piece can fail on its own: a scope that drifts from the tree, a staging copy
mutmut cannot name mutants in, and a score under the floor.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import scripts.mutation_probe as probe
from scripts.walk_primitives import read_file_text
from tests.workflows._model import workflow
from utils.paths import REPO_ROOT

_STATS = {"total": 100, "no_tests": 0, "skipped": 0, "killed": 50}
# Measured 2026-12-15 over the derived scope: 1844 source lines scored in 107s wall.
_MEASURED_SOURCE_LINES = 1844
_MEASURED_WALL_SECONDS = 107.0
_MINIMUM_TIMEOUT_HEADROOM = 4.0


def _workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n', encoding="utf-8")
    (root / "pytest.ini").write_text(
        "[pytest]\naddopts = -q\nfilterwarnings = error\ntimeout = 120\n", encoding="utf-8"
    )
    (root / "README.md").write_text("# fixture\n", encoding="utf-8")
    return root


def _member(root: Path, name: str, *, lines: int, tests: bool = True) -> Path:
    member = root / "packages" / name
    (member / "src" / name).mkdir(parents=True)
    (member / "src" / name / "__init__.py").write_text("VALUE = 1\n" * lines, encoding="utf-8")
    (member / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n')
    if tests:
        (member / "tests").mkdir()
        (member / "tests" / "test_value.py").write_text("def test_value() -> None:\n    assert True\n")
    return member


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


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A staged directory and a stubbed runner, so main() exercises only the verdict."""
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(
        probe, "mutation_scope", lambda _root: ("packages/beta", "packages/beta/src", "tests")
    )
    monkeypatch.setattr(probe, "stage", lambda _root, _scope, **_kwargs: staging)
    monkeypatch.setattr(probe, "run_scope", lambda _staging: None)
    return staging


@pytest.mark.parametrize(
    ("killed", "code", "message"),
    [
        (49, 1, "49.00 is below the floor 50.00"),
        (50, 0, "mutation score 50.00: 50 killed of 100 considered"),
    ],
)
def test_the_verdict_is_the_floor_comparison(
    staged: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    killed: int,
    code: int,
    message: str,
) -> None:
    assert staged.is_dir()
    monkeypatch.setattr(probe, "_stats", lambda _staging: {**_STATS, "killed": killed})
    assert probe.main([]) == code
    captured = capsys.readouterr()
    assert message in captured.out + captured.err, captured


def test_a_failed_mutmut_run_never_reports_a_score(
    staged: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(_staging: Path) -> None:
        raise SystemExit(2)

    assert staged.is_dir()
    monkeypatch.setattr(probe, "run_scope", refuse)
    assert probe.main([]) == 1
    error = capsys.readouterr().err
    assert "mutmut run failed: 2; no score was measured" in error, error


def test_a_failed_stats_export_never_reports_a_score(
    staged: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = FileNotFoundError("mutmut wrote no stats file")

    def refuse(_staging: Path) -> dict[str, object]:
        raise missing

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
    staged: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    malformed: dict[str, object],
    needle: str,
) -> None:
    def returns_malformed(_staging: Path) -> dict[str, object]:
        return malformed

    assert staged.is_dir()
    monkeypatch.setattr(probe, "_stats", returns_malformed)
    assert probe.main([]) == 1
    error = capsys.readouterr().err
    assert f"mutmut stats rejected: {needle}" in error, error
    assert "no score was measured" in error, error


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


def test_partition_covers_every_source_file_exactly_once() -> None:
    files = tuple(Path(f"pkg/src/m{i}.py") for i in range(7))
    for shard_count in (1, 2, 3, 4, 7):
        owned: list[Path] = []
        for index in range(1, shard_count + 1):
            owned.extend(probe.partition_paths(files, index, shard_count))
        assert sorted(owned) == sorted(files), (shard_count, owned)
        assert len(owned) == len(files), (shard_count, len(owned))


def test_shard_totals_sum_to_full_scope_count() -> None:
    files = probe.mutation_source_files(REPO_ROOT, probe.mutation_scope(REPO_ROOT))
    full = len(files)
    for shard_count in (2, 3, 4):
        total = sum(
            len(probe.partition_paths(files, index, shard_count)) for index in range(1, shard_count + 1)
        )
        assert total == full, (shard_count, total, full)


def test_merge_sums_counts_and_scores() -> None:
    shards = [
        {
            "killed": 10,
            "survived": 2,
            "total": 12,
            "no_tests": 1,
            "skipped": 0,
            "suspicious": 0,
            "timeout": 0,
            "segfault": 0,
        },
        {
            "killed": 5,
            "survived": 3,
            "total": 8,
            "no_tests": 0,
            "skipped": 1,
            "suspicious": 0,
            "timeout": 0,
            "segfault": 0,
        },
    ]
    merged = probe.merge_shard_stats(shards, expected_count=2)
    assert merged == {
        "killed": 15,
        "survived": 5,
        "total": 20,
        "no_tests": 1,
        "skipped": 1,
        "suspicious": 0,
        "timeout": 0,
        "segfault": 0,
    }
    measured = probe.score(merged)
    assert measured == probe.score(merged)


def _one_shard() -> dict[str, int]:
    return {
        "killed": 1,
        "survived": 0,
        "total": 1,
        "no_tests": 0,
        "skipped": 0,
        "suspicious": 0,
        "timeout": 0,
        "segfault": 0,
    }


def test_merge_fails_closed_on_missing_shard() -> None:
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([_one_shard()], expected_count=2)
    assert "missing shard stats: expected 2, found 1" in str(caught.value)


def test_merge_fails_closed_on_duplicate_shard() -> None:
    shard = _one_shard()
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([shard, dict(shard)])
    assert "duplicate shard stats" in str(caught.value)


def test_merge_fails_closed_on_malformed_shard() -> None:
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([{"total": 1}], expected_count=1)
    assert "mutation stats carry no integer 'killed'" in str(caught.value)


def test_workflow_mutation_probe_is_a_four_shard_matrix() -> None:
    job = workflow("weekly").jobs["mutation-probe"]
    assert job.strategy is not None
    assert job.strategy.matrix.get("shard") == [1, 2, 3, 4]


def test_workflow_has_mutation_probe_summary_job() -> None:
    jobs = workflow("weekly").jobs
    assert "mutation-probe-summary" in jobs
    summary = jobs["mutation-probe-summary"]
    assert "mutation-probe" in (summary.needs or ())


def test_merge_cli_fails_closed_on_missing_shard(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shard_dir = tmp_path / "stats"
    shard_dir.mkdir()
    single = shard_dir / "a.json"
    single.write_text(
        '{"killed": 1, "survived": 0, "total": 1, "no_tests": 0, "skipped": 0, '
        '"suspicious": 0, "timeout": 0, "segfault": 0}'
    )
    assert probe.main(["--merge", str(shard_dir), "--shard-count", "2"]) == 1
    captured = capsys.readouterr()
    assert "missing shard stats: expected 2, found 1" in captured.err + captured.out
