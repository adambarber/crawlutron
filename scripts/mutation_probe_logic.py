"""Pure partition, stats, and merge logic for the weekly mutation probe."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from scripts.walk_primitives import files_on_disk, read_file_text

SCORE_FLOOR = 50.0
MUTMUT_RUN_ARGS = ("run", "--max-children", "4")
MUTMUT_STATS_ARGS = ("export-cicd-stats",)
STAGING_SOURCE_DIR = "src"
STATS_RELATIVE = Path("mutants") / "mutmut-cicd-stats.json"
REQUIRED_STAT_KEYS = (
    "killed",
    "survived",
    "total",
    "no_tests",
    "skipped",
    "suspicious",
    "timeout",
    "segfault",
)
MUTATION_STAT_KEYS = REQUIRED_STAT_KEYS


def mutation_source_files(root: Path, scope: tuple[str, str, str]) -> tuple[Path, ...]:
    """Every python source file in the scope's source tree, sorted by path."""
    _member, source, _tests = scope
    return tuple(sorted(files_on_disk(root / source, "*.py")))


def _validate_shard(shard_index: object, shard_count: object) -> None:
    """Refuse an incomplete or out-of-range shard coordinate by name."""
    if not isinstance(shard_count, int) or isinstance(shard_count, bool) or shard_count <= 0:
        raise ValueError(f"shard count must be a positive integer, got {shard_count!r}")
    if not isinstance(shard_index, int) or isinstance(shard_index, bool):
        raise ValueError(f"shard index must be an integer, got {shard_index!r}")
    if shard_index < 1 or shard_index > shard_count:
        raise ValueError(f"shard index {shard_index} is outside 1..{shard_count}")


def partition_paths(paths: Sequence[Path], shard_index: int, shard_count: int) -> tuple[Path, ...]:
    """The contiguous slice of ``paths`` owned by one shard, 1-based."""
    _validate_shard(shard_index, shard_count)
    ordered = tuple(sorted(paths))
    if not ordered:
        return ()
    chunk_size = (len(ordered) + shard_count - 1) // shard_count
    start = (shard_index - 1) * chunk_size
    return ordered[start : start + chunk_size]


def shard_index_for_path(path: Path, paths: Sequence[Path], shard_count: int) -> int:
    """Which 1-based shard owns ``path`` under the same contiguous partition."""
    ordered = tuple(sorted(paths))
    if path not in ordered:
        raise ValueError(f"{path} is not in the shard input set")
    position = ordered.index(path)
    chunk_size = (len(ordered) + shard_count - 1) // shard_count
    return (position // chunk_size) + 1


def _only_mutate_patterns(scope: tuple[str, str, str], files: Sequence[Path], root: Path) -> tuple[str, ...]:
    """mutmut ``only_mutate`` globs for one shard's files, relative to staging."""
    _member, source, _tests = scope
    source_root = root / source
    patterns: list[str] = []
    for path in files:
        relative = path.relative_to(source_root).as_posix()
        patterns.append(f"{STAGING_SOURCE_DIR}/{relative}")
    return tuple(patterns)


def _count(stats: Mapping[str, object], key: str) -> int:
    value = stats.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"mutation stats carry no integer {key!r}: {stats}")
    if value < 0:
        raise ValueError(f"mutation stats carry negative {key!r}: {value!r}")
    return value


def considered_mutants(stats: Mapping[str, object]) -> int:
    """Mutants the selected tests could ever see: total minus uncovered and skipped."""
    return _count(stats, "total") - _count(stats, "no_tests") - _count(stats, "skipped")


def score(stats: Mapping[str, object]) -> float:
    """Killed mutants over the tested denominator."""
    considered = considered_mutants(stats)
    if considered <= 0:
        raise ValueError(f"mutation stats describe no testable mutant: {stats}")
    return round(100.0 * _count(stats, "killed") / considered, 2)


def validate_stats(stats: Mapping[str, object]) -> None:
    """Refuse stats missing any required count or carrying a bad count."""
    if not isinstance(stats, Mapping):
        raise ValueError(f"malformed mutation stats: expected a JSON object, got {stats!r}")
    for key in REQUIRED_STAT_KEYS:
        _count(stats, key)


def _shard_identity(stats: Mapping[str, object]) -> tuple[int, int]:
    index = stats.get("shard_index")
    count = stats.get("shard_count")
    if not isinstance(index, int) or isinstance(index, bool):
        raise ValueError(f"malformed shard stats: shard_index must be an integer, got {index!r}")
    if not isinstance(count, int) or isinstance(count, bool):
        raise ValueError(f"malformed shard stats: shard_count must be an integer, got {count!r}")
    if count <= 0:
        raise ValueError(f"malformed shard stats: shard_count must be a positive integer, got {count!r}")
    if index < 1 or index > count:
        raise ValueError(f"malformed shard stats: shard_index {index} is outside 1..{count}")
    return index, count


def merge_shard_stats(
    stats_list: Sequence[Mapping[str, object] | Path | str],
    expected_count: int | None = None,
) -> dict[str, int]:
    """Sum shard stats; fail closed on missing, duplicate, or bad identity."""
    if expected_count is None:
        raise ValueError("missing shard stats: expected_count is required")
    if not isinstance(expected_count, int) or isinstance(expected_count, bool) or expected_count <= 0:
        raise ValueError(f"shard count must be a positive integer, got {expected_count!r}")

    loaded: list[Mapping[str, object]] = []
    for item in stats_list:
        if isinstance(item, (str, Path)):
            path = Path(item)
            if not path.is_file():
                raise ValueError(f"missing shard stats file: {path}")
            try:
                data = json.loads(read_file_text(path))
            except (OSError, json.JSONDecodeError) as failure:
                raise ValueError(f"malformed shard stats {path}: {failure}") from failure
            if not isinstance(data, dict):
                raise ValueError(f"malformed shard stats {path}: expected a JSON object")
            loaded.append(data)
        else:
            loaded.append(item)

    if len(loaded) != expected_count:
        raise ValueError(f"missing shard stats: expected {expected_count}, found {len(loaded)}")

    seen: set[int] = set()
    for stats in loaded:
        index, count = _shard_identity(stats)
        if count != expected_count:
            raise ValueError(
                f"malformed shard stats: shard_count {count} does not match expected {expected_count}"
            )
        if index in seen:
            raise ValueError(f"duplicate shard stats: shard_index {index} reported more than once")
        seen.add(index)
        validate_stats(stats)

    expected = set(range(1, expected_count + 1))
    missing = sorted(expected - seen)
    if missing:
        raise ValueError(f"missing shard stats: missing shard indices {missing}")

    merged = {key: 0 for key in MUTATION_STAT_KEYS}
    for stats in loaded:
        for key in MUTATION_STAT_KEYS:
            merged[key] += _count(stats, key)
    return merged


merge_stats = merge_shard_stats
