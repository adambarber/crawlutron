"""Shard/merge/workflow contract tests for the weekly mutation probe."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import scripts.mutation_probe as probe
from scripts.walk_primitives import read_file_text
from tests._mutation_probe_support import _STATS, _member, _merge_cli_error, _shard, _staged, _workspace
from tests.workflows._model import PermissionLevel, PermissionScope, workflow
from utils.paths import REPO_ROOT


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


@pytest.mark.parametrize(
    ("value", "message"),
    [(-1, "mutation stats carry negative 'killed': -1"), ("1", "mutation stats carry no integer 'killed'")],
)
def test_merge_cli_fails_closed_on_bad_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: object, message: str
) -> None:
    bad: dict[str, object] = dict(_shard(1, 1))
    bad["killed"] = value
    shard_dir = tmp_path / "stats"
    shard_dir.mkdir()
    (shard_dir / "0.json").write_text(json.dumps(bad))
    assert probe.main(["--merge", str(shard_dir), "--shard-count", "1"]) == 1
    assert message in capsys.readouterr().err


def test_merge_cli_fails_closed_on_missing_expected_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shard_dir = tmp_path / "stats"
    shard_dir.mkdir()
    (shard_dir / "0.json").write_text(json.dumps(_shard(1, 1)))
    assert probe.main(["--merge", str(shard_dir)]) == 1
    err = capsys.readouterr().err
    assert "missing shard stats: expected_count is required" in err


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


def test_no_shard_run_does_not_write_cwd_stats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """named mutant: CWD side-effect default restored -> local run dirties repo."""
    _staged(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe, "_stats", lambda _staging: {**_STATS, "killed": 50})
    assert probe.main([]) == 0
    assert not (tmp_path / "mutmut-cicd-stats.json").exists()


def test_shard_run_writes_stats_to_explicit_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """named mutant: explicit stats-output ignored -> workflow artifact missing."""
    _staged(tmp_path, monkeypatch)
    monkeypatch.setattr(probe, "_stats", lambda _staging: {**_STATS, "killed": 50})
    out = tmp_path / "out" / "stats.json"
    assert probe.main(["--shard-index", "1", "--shard-count", "1", "--stats-output", str(out)]) == 0
    data = json.loads(read_file_text(out))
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
    assert wf.permissions.get(PermissionScope.CONTENTS) == PermissionLevel.READ
    assert wf.concurrency is not None


def test_partition_paths_refuses_non_integer_shard_index() -> None:
    """named mutant: type guard removed -> wrong shard selected silently."""
    with pytest.raises(ValueError) as caught:
        probe.partition_paths([Path("a.py")], "1", 2)  # type: ignore[arg-type]
    assert "shard index must be an integer" in str(caught.value)


def test_partition_paths_empty_input_returns_empty() -> None:
    assert probe.partition_paths([], 1, 2) == ()


def test_shard_index_for_path_maps_position_to_contiguous_shard() -> None:
    files = [Path("pkg/b.py"), Path("pkg/a.py"), Path("pkg/c.py")]
    assert probe.shard_index_for_path(Path("pkg/a.py"), files, 2) == 1
    assert probe.shard_index_for_path(Path("pkg/b.py"), files, 2) == 1
    assert probe.shard_index_for_path(Path("pkg/c.py"), files, 2) == 2


def test_shard_index_for_path_refuses_unknown_file() -> None:
    with pytest.raises(ValueError) as caught:
        probe.shard_index_for_path(Path("pkg/missing.py"), [Path("pkg/a.py")], 2)
    assert "is not in the shard input set" in str(caught.value)


def test_only_mutate_patterns_are_staged_src_relative() -> None:
    root = Path("/repo")
    scope = ("packages/beta", "packages/beta/src", "packages/beta/tests")
    files = [root / "packages/beta/src/beta/__init__.py", root / "packages/beta/src/beta/util.py"]
    assert probe._only_mutate_patterns(scope, files, root) == (
        "src/beta/__init__.py",
        "src/beta/util.py",
    )


def test_validate_stats_refuses_non_mapping() -> None:
    with pytest.raises(ValueError) as caught:
        probe.validate_stats(["not", "a", "mapping"])  # type: ignore[arg-type]
    assert "expected a JSON object" in str(caught.value)


@pytest.mark.parametrize(
    ("shards", "expected_count", "message"),
    [
        ([{**_shard(1, 1), "shard_count": 0}], 1, "shard_count must be a positive integer, got 0"),
        ([{**_shard(1, 2), "shard_index": 0}, _shard(2, 2)], 2, "shard_index 0 is outside 1..2"),
    ],
)
def test_merge_fails_closed_on_invalid_identity_values(
    shards: list[dict[str, object]], expected_count: int, message: str
) -> None:
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats(shards, expected_count=expected_count)
    assert message in str(caught.value)


@pytest.mark.parametrize("expected_count", [0, -1, "2", True])
def test_merge_rejects_bad_expected_count(expected_count: object) -> None:
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([], expected_count=expected_count)  # type: ignore[arg-type]
    assert "shard count must be a positive integer" in str(caught.value)


def test_merge_reads_shard_stats_from_paths(tmp_path: Path) -> None:
    shard_file = tmp_path / "1.json"
    shard_file.write_text(json.dumps(_shard(1, 1, killed=3, total=3)), encoding="utf-8")
    merged = probe.merge_shard_stats([shard_file], expected_count=1)
    assert merged["killed"] == 3
    assert merged["total"] == 3


def test_merge_rejects_missing_shard_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([tmp_path / "missing.json"], expected_count=1)
    assert "missing shard stats file" in str(caught.value)


def test_merge_rejects_malformed_shard_json_file(tmp_path: Path) -> None:
    shard_file = tmp_path / "1.json"
    shard_file.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([shard_file], expected_count=1)
    assert "malformed shard stats" in str(caught.value)


def test_merge_rejects_non_object_shard_json_file(tmp_path: Path) -> None:
    shard_file = tmp_path / "1.json"
    shard_file.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        probe.merge_shard_stats([shard_file], expected_count=1)
    assert "expected a JSON object" in str(caught.value)
