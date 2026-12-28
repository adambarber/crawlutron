"""The weekly mutation probe: derived scope, staged layout, and a pinned score floor."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import scripts.mutation_probe as probe
from scripts.walk_primitives import read_file_text
from tests.workflows._model import workflow
from utils.paths import REPO_ROOT


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(
        probe, "mutation_scope", lambda _root: ("packages/beta", "packages/beta/src", "tests")
    )
    monkeypatch.setattr(probe, "stage", lambda _root, _scope, **_kwargs: staging)
    monkeypatch.setattr(probe, "run_scope", lambda _staging: None)
    return staging


_STATS = {"total": 100, "no_tests": 0, "skipped": 0, "killed": 50}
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


def _shard(index: int, count: int, **overrides: int) -> dict[str, int]:
    stats = {
        "killed": 1,
        "survived": 0,
        "total": 1,
        "no_tests": 0,
        "skipped": 0,
        "suspicious": 0,
        "timeout": 0,
        "segfault": 0,
        "shard_index": index,
        "shard_count": count,
    }
    stats.update(overrides)
    return stats


def test_merge_sums_counts_and_scores() -> None:
    """named mutant: sum omits one field -> score/count wrong."""
    shards = [
        _shard(1, 2, killed=10, survived=2, total=12, no_tests=1),
        _shard(2, 2, killed=5, survived=3, total=8, skipped=1),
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
    assert probe.score(merged) == 83.33


def test_merge_allows_identical_counts_for_distinct_shards() -> None:
    """named mutant: duplicate-by-content rejects identical counts -> false positive."""
    merged = probe.merge_shard_stats([_shard(1, 2), _shard(2, 2)], expected_count=2)
    assert merged["killed"] == 2
    assert merged["total"] == 2


def test_merge_fails_closed_on_missing_shard() -> None:
    """named mutant: missing-expected-count check removed -> partial merge accepted."""
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([_shard(1, 2)], expected_count=2)
    assert "missing shard stats: expected 2, found 1" in str(caught.value)


def test_merge_fails_closed_on_missing_expected_count() -> None:
    """named mutant: missing-expected-count default accepted -> silent partial merge."""
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([_shard(1, 1)])
    assert "expected_count is required" in str(caught.value)


def test_merge_fails_closed_on_duplicate_shard_index() -> None:
    """named mutant: duplicate-by-index check removed -> double-counted shard."""
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([_shard(1, 2), _shard(1, 2, killed=2, total=2)], expected_count=2)
    assert "duplicate shard stats: shard_index 1 reported more than once" in str(caught.value)


def test_merge_fails_closed_on_missing_index_gap() -> None:
    """named mutant: gap check removed -> missing shard index accepted."""
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([_shard(1, 3), _shard(3, 3)], expected_count=3)
    assert "missing shard stats: expected 3, found 2" in str(caught.value)


def test_merge_fails_closed_on_malformed_shard_identity() -> None:
    """named mutant: identity validation removed -> unkeyed shard merged."""
    bad = {k: v for k, v in _shard(1, 1).items() if not k.startswith("shard_")}
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([bad], expected_count=1)
    assert "shard_index must be an integer" in str(caught.value)


def test_merge_fails_closed_on_malformed_shard_count() -> None:
    """named mutant: shard_count consistency check removed -> mixed shard sets merged."""
    shard: dict[str, object] = dict(_shard(1, 2))
    shard["shard_count"] = "2"
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([shard], expected_count=1)
    assert "shard_count must be an integer" in str(caught.value)


def test_merge_fails_closed_on_shard_count_mismatch() -> None:
    """named mutant: embedded shard_count mismatch accepted -> wrong shard set merged."""
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([_shard(1, 2)], expected_count=1)
    assert "shard_count 2 does not match expected 1" in str(caught.value)


@pytest.mark.parametrize("field", list(probe.REQUIRED_STAT_KEYS))
def test_merge_fails_closed_on_negative_count(field: str) -> None:
    """named mutant: negative-count check removed -> negative total corrupts score."""
    shard = _shard(1, 1, **{field: -1})
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([shard], expected_count=1)
    assert f"negative {field!r}" in str(caught.value)


@pytest.mark.parametrize("field", list(probe.REQUIRED_STAT_KEYS))
def test_merge_fails_closed_on_non_int_count(field: str) -> None:
    """named mutant: type check removed -> string/bool count corrupts score."""
    shard: dict[str, object] = dict(_shard(1, 1))
    shard[field] = "1"
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([shard], expected_count=1)
    assert f"no integer {field!r}" in str(caught.value)


def test_merge_fails_closed_on_malformed_shard() -> None:
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([{"total": 1, "shard_index": 1, "shard_count": 1}], expected_count=1)
    assert "mutation stats carry no integer 'killed'" in str(caught.value)


def _merge_cli_error(tmp_path: Path, capsys: pytest.CaptureFixture[str], *shards: dict[str, object]) -> str:
    shard_dir = tmp_path / "stats"
    shard_dir.mkdir()
    for index, shard in enumerate(shards):
        (shard_dir / f"{index}.json").write_text(json.dumps(shard))
    expected = str(shards[0].get("shard_count", len(shards))) if shards else "2"
    assert probe.main(["--merge", str(shard_dir), "--shard-count", expected]) == 1
    return capsys.readouterr().err


def test_merge_cli_fails_closed_on_missing_shard(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    err = _merge_cli_error(tmp_path, capsys, _shard(1, 2))
    assert "missing shard stats: expected 2, found 1" in err


def test_merge_cli_fails_closed_on_floor_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """named mutant: floor comparison bypassed -> below-floor aggregate passes."""
    err = _merge_cli_error(
        tmp_path,
        capsys,
        _shard(1, 2, killed=1, survived=9, total=10),
        _shard(2, 2, killed=0, survived=10, total=10),
    )
    assert "mutation score 5.00 is below the floor 50.00" in err


def test_empty_shard_refuses_instead_of_mutating_whole_scope(tmp_path: Path) -> None:
    """named mutant: empty-shard-only_mutate dropped -> whole scope mutated silently."""
    root = _workspace(tmp_path / "repo")
    _member(root, "beta", lines=4)
    scope = probe.mutation_scope(root)
    files = probe.mutation_source_files(root, scope)
    # shard_count larger than file count guarantees at least one empty shard
    shard_count = len(files) + 1
    empty_index = None
    for index in range(1, shard_count + 1):
        if not probe.partition_paths(files, index, shard_count):
            empty_index = index
            break
    assert empty_index is not None
    with pytest.raises(ValueError) as caught:
        probe.stage(root, scope, shard_index=empty_index, shard_count=shard_count)
    assert "selected no source files; refusing to mutate the whole scope" in str(caught.value)
    # prove no staging dir/config was produced
    assert not list((tmp_path / "repo").glob(".mutmut-staging-*"))


def test_no_shard_run_does_not_write_cwd_stats(
    staged: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """named mutant: CWD side-effect default restored -> local run dirties repo."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe, "_stats", lambda _staging: {**_STATS, "killed": 50})
    assert probe.main([]) == 0
    assert not (tmp_path / "mutmut-cicd-stats.json").exists()


def test_shard_run_writes_stats_to_explicit_path(
    staged: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """named mutant: explicit stats-output ignored -> workflow artifact missing."""
    monkeypatch.setattr(probe, "_stats", lambda _staging: {**_STATS, "killed": 50})
    out = tmp_path / "out" / "stats.json"
    assert probe.main(["--shard-index", "1", "--shard-count", "1", "--stats-output", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["shard_index"] == 1
    assert data["shard_count"] == 1
    assert data["killed"] == 50


def test_workflow_mutation_probe_is_a_four_shard_matrix() -> None:
    job = workflow("weekly").jobs["mutation-probe"]
    assert job.strategy is not None
    assert job.strategy.fail_fast is False
    assert job.strategy.matrix.get("shard") == [1, 2, 3, 4]
    assert job.timeout_minutes == 30


def test_workflow_mutation_probe_wires_shard_artifacts_and_merge() -> None:
    """named mutant: artifact name/path mismatch -> summary cannot merge shards."""
    wf = workflow("weekly")
    probe_job = wf.jobs["mutation-probe"]
    summary = wf.jobs["mutation-probe-summary"]
    assert summary.needs == ("mutation-probe",)
    assert summary.if_ == "${{ !cancelled() }}"

    run_step = probe_job.step_named("Run the bounded weekly mutation probe shard")
    assert "--shard-index ${{ matrix.shard }} --shard-count 4" in (run_step.run or "")
    assert "--stats-output mutmut-cicd-stats.json" in (run_step.run or "")

    upload = probe_job.step_named("Upload mutation probe stats")
    assert upload.with_.get("name") == "mutation-probe-stats-${{ matrix.shard }}"
    assert upload.with_.get("path") == "mutmut-cicd-stats.json"
    assert upload.with_.get("if-no-files-found") == "error"

    download = summary.step_named("Download mutation probe stats")
    assert download.with_.get("pattern") == "mutation-probe-stats-*"
    assert download.with_.get("path") == "mutation-probe-stats"
    assert "if-no-files-found" not in download.with_

    merge = summary.step_named("Merge shard stats and enforce the floor")
    assert (merge.run or "") == (
        ".venv/bin/python -m scripts.mutation_probe --merge mutation-probe-stats --shard-count 4"
    )

    refuse = summary.step_named("Refuse a failed shard set")
    assert refuse.if_ == "${{ needs.mutation-probe.result != 'success' }}"


def test_workflow_preserves_permissions_and_concurrency() -> None:
    wf = workflow("weekly")
    assert str(wf.permissions.get("contents")) == "read" or wf.permissions.get("contents") == "read"
    assert wf.concurrency is not None
