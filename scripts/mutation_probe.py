"""Stage one member as ``src/`` and score its mutants against a pinned floor.

mutmut 3 names mutants from a top-level ``src`` directory; this workspace keeps
sources under ``packages/*/src``, so the scope is derived from the manifest.
"""

from __future__ import annotations

import argparse
import configparser
import io
import json
import os
import shlex
import shutil
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from scripts.walk_primitives import discovered_files, files_on_disk, read_file_text
from utils.paths import REPO_ROOT, uv_workspace_members, workspace_package_dirs

# Historical measurement: 751/1333 killed in 107s. #2514 did not re-run the probe.
# Floor stays a conservative lower bound, never above a measured score.
SCORE_FLOOR = 50.0
MUTMUT_RUN_ARGS = ("run", "--max-children", "4")
MUTMUT_STATS_ARGS = ("export-cicd-stats",)
STAGING_SOURCE_DIR = "src"
STATS_RELATIVE = Path("mutants") / "mutmut-cicd-stats.json"
DEFAULT_SHARD_COUNT = 4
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


def workspace_members(root: Path) -> tuple[Path, ...]:
    """Every member directory the root manifest declares, sorted by path."""
    if not uv_workspace_members(root):
        raise ValueError(f"{root / 'pyproject.toml'}: [tool.uv.workspace] declares no member globs")
    return tuple(sorted(path for member, path in workspace_package_dirs(root).items() if member != "."))


def _source_lines(directory: Path) -> int:
    """Line count of one directory's python sources, read through the door."""
    return sum(len(read_file_text(path).splitlines()) for path in files_on_disk(directory, "*.py"))


def mutation_scope(root: Path) -> tuple[str, str, str]:
    """The smallest member owning both ``src/`` and a ``tests/`` home, as paths.

    A member without its own tests cannot be scored from its own evidence, and the
    smallest source tree keeps the run inside the job's budget.
    """
    candidates = [
        member
        for member in workspace_members(root)
        if files_on_disk(member / "src", "*.py") and files_on_disk(member / "tests", "test_*.py")
    ]
    if not candidates:
        raise ValueError(f"{root}: no workspace member ships both src/ and its own tests/ home")
    chosen = min(candidates, key=lambda member: (_source_lines(member / "src"), member.as_posix()))
    return (
        chosen.relative_to(root).as_posix(),
        (chosen / "src").relative_to(root).as_posix(),
        (chosen / "tests").relative_to(root).as_posix(),
    )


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


def partition_paths(
    paths: Sequence[Path], shard_index: int, shard_count: int
) -> tuple[Path, ...]:
    """The contiguous slice of ``paths`` owned by one shard, 1-based.

    Every input appears in exactly one shard and the union is the input set.
    """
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


def _only_mutate_patterns(
    scope: tuple[str, str, str], files: Sequence[Path], root: Path
) -> tuple[str, ...]:
    """mutmut ``only_mutate`` globs for one shard's files, relative to staging."""
    _member, source, _tests = scope
    source_root = root / source
    patterns: list[str] = []
    for path in files:
        relative = path.relative_to(source_root).as_posix()
        patterns.append(f"{STAGING_SOURCE_DIR}/{relative}")
    return tuple(patterns)


def _mirror(root: Path, staging: Path) -> None:
    """Copy every tracked file into ``staging``: the selected tests read the repo's shape."""
    for source in discovered_files(root, "*"):
        target = staging / source.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _top_level_entries(directory: Path) -> list[str]:
    """The distinct top-level names under ``directory``, sorted, from its file walk."""
    return sorted({path.relative_to(directory).parts[0] for path in files_on_disk(directory, "*")})


def _mutmut_config(staging: Path, tests: str, only_mutate: Sequence[str] = ()) -> str:
    """The staged ``[tool.mutmut]`` table: the ``src`` overlay, the selection, the copy set."""
    copy = [
        f"{name}/" if (staging / name).is_dir() else name
        for name in _top_level_entries(staging)
        if name != STAGING_SOURCE_DIR
    ]
    lines = [
        "\n[tool.mutmut]\n",
        f"source_paths = {json.dumps([STAGING_SOURCE_DIR])}\n",
        f"also_copy = {json.dumps(copy)}\n",
        f"pytest_add_cli_args_test_selection = {json.dumps([tests])}\n",
        'pytest_add_cli_args = ["-p", "no:randomly"]\n',
        f"pytest_add_cli_args_stats_run = {json.dumps(['-q'])}\n",
    ]
    if only_mutate:
        lines.append(f"only_mutate = {json.dumps(list(only_mutate))}\n")
    return "".join(lines)


def _staged_pytest_ini(root: Path, tests: str) -> str:
    """The root pytest.ini's own settings with ``testpaths`` narrowed to the staged tests.

    ``filterwarnings`` relaxes to ``default``; xdist ``-n``/``--dist`` is dropped so
    mutmut's ``--max-children`` is the only parallelism. Marker filter survives."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(read_file_text(root / "pytest.ini"))
    parser["pytest"]["testpaths"] = tests
    parser["pytest"]["filterwarnings"] = "default"
    addopts = parser["pytest"].get("addopts", "")
    tokens = shlex.split(addopts)
    filtered: list[str] = []
    index = 0
    while index < len(tokens):
        entry = tokens[index]
        if entry in ("-n", "--dist", "--numprocesses"):
            index += 2
            continue
        if entry.startswith("-n") or entry.startswith("--dist=") or entry.startswith("--numprocesses="):
            index += 1
            continue
        filtered.append(entry)
        index += 1
    parser["pytest"]["addopts"] = shlex.join(filtered)
    output = io.StringIO()
    parser.write(output)
    return output.getvalue()


def stage(
    root: Path,
    scope: tuple[str, str, str],
    only_mutate: Sequence[str] = (),
    shard_index: int | None = None,
    shard_count: int | None = None,
) -> Path:
    """Build the scratch project mutmut can name mutants in; return its root."""
    if shard_index is not None or shard_count is not None:
        if shard_index is None or shard_count is None:
            raise ValueError("shard mode requires both shard_index and shard_count")
        _validate_shard(shard_index, shard_count)
        files = mutation_source_files(root, scope)
        shard_files = partition_paths(files, shard_index, shard_count)
        only_mutate = _only_mutate_patterns(scope, shard_files, root)
    _member, source, tests = scope
    manifest = root / "pyproject.toml"
    if "[tool.mutmut]" in read_file_text(manifest):
        raise ValueError("the root pyproject.toml already declares [tool.mutmut]; the probe stages its own")
    staging = Path(tempfile.mkdtemp(prefix="crawlutron-mutation-"))
    _mirror(root, staging)
    shutil.copytree(root / source, staging / STAGING_SOURCE_DIR, dirs_exist_ok=True)
    staged_manifest = staging / "pyproject.toml"
    staged_manifest.write_text(
        read_file_text(staged_manifest) + _mutmut_config(staging, tests, only_mutate), encoding="utf-8"
    )
    (staging / "pytest.ini").write_text(_staged_pytest_ini(root, tests), encoding="utf-8")
    return staging


def mutmut_cli(staging: Path, argv: Sequence[str]) -> None:
    """Drive the pinned CLI in-process after entering ``staging``; its config loads at import."""
    previous = Path.cwd()
    os.chdir(staging)
    try:
        for name in [module for module in sys.modules if module.split(".")[0] == "mutmut"]:
            del sys.modules[name]
        from mutmut.__main__ import cli

        cli.main(tuple(argv), standalone_mode=False)
    finally:
        os.chdir(previous)


def run_scope(staging: Path, mutant_names: Sequence[str] = ()) -> None:
    """Score every mutant in the staged scope; a CLI refusal raises instead of scoring."""
    argv: list[str] = list(MUTMUT_RUN_ARGS)
    argv.extend(mutant_names)
    mutmut_cli(staging, argv)


def _stats(staging: Path) -> dict[str, object]:
    """Export and read mutmut's CI stats; a missing file is a failed probe, not a score."""
    mutmut_cli(staging, MUTMUT_STATS_ARGS)
    path = staging / STATS_RELATIVE
    if not path.is_file():
        raise FileNotFoundError(f"mutmut wrote no stats file at {path}")
    data = json.loads(read_file_text(path))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: stats are not a JSON object")
    return data


def _count(stats: Mapping[str, object], key: str) -> int:
    value = stats.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"mutation stats carry no integer {key!r}: {stats}")
    return value


def considered_mutants(stats: Mapping[str, object]) -> int:
    """Mutants the selected tests could ever see: total minus uncovered and skipped."""
    return _count(stats, "total") - _count(stats, "no_tests") - _count(stats, "skipped")


def score(stats: Mapping[str, object]) -> float:
    """Killed mutants over the tested denominator: killed / (total - no_tests - skipped).

    Against mutmut's (killed + timeout) / (total - skipped): stricter on timeouts, more lenient on uncovered.
    (Measured 56.34 here vs mutmut's 51.58 on the same stats.)
    """
    considered = considered_mutants(stats)
    if considered <= 0:
        raise ValueError(f"mutation stats describe no testable mutant: {stats}")
    return round(100.0 * _count(stats, "killed") / considered, 2)


def validate_stats(stats: Mapping[str, object]) -> None:
    """Refuse stats missing any required count or carrying a non-integer count."""
    if not isinstance(stats, Mapping):
        raise ValueError(f"malformed mutation stats: expected a JSON object, got {stats!r}")
    for key in REQUIRED_STAT_KEYS:
        _count(stats, key)


def _summary(stats: Mapping[str, object], measured: float) -> str:
    """One line: the score, the counts behind it, and the floor it is judged by."""
    timeouts = stats.get("timeout")
    timeout_text = f"{timeouts} timeouts" if isinstance(timeouts, int) else "timeouts unrecorded"
    killed = stats["killed"]
    uncovered = stats["no_tests"]
    return (
        f"mutation score {measured:.2f}: {killed} killed of {considered_mutants(stats)} considered "
        f"({stats['total']} total, {uncovered} uncovered, {timeout_text}; floor {SCORE_FLOOR:.2f})"
    )


def _verdict(measured: float) -> int:
    """The job's verdict: below the floor is a failure that names the floor."""
    if measured < SCORE_FLOOR:
        print(f"mutation score {measured:.2f} is below the floor {SCORE_FLOOR:.2f}", file=sys.stderr)
        return 1
    return 0


def merge_shard_stats(
    stats_list: Sequence[Mapping[str, object] | Path | str],
    expected_count: int | None = None,
) -> dict[str, int]:
    """Sum every required count across shard stats; fail closed on gaps or bad data."""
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

    if expected_count is not None:
        if not isinstance(expected_count, int) or isinstance(expected_count, bool) or expected_count <= 0:
            raise ValueError(f"shard count must be a positive integer, got {expected_count!r}")
        if len(loaded) != expected_count:
            raise ValueError(
                f"missing shard stats: expected {expected_count}, found {len(loaded)}"
            )

    # Duplicate detection by canonical content.
    seen: set[str] = set()
    for stats in loaded:
        key = json.dumps(stats, sort_keys=True)
        if key in seen:
            raise ValueError("duplicate shard stats: two shards reported identical counts")
        seen.add(key)

    merged = {key: 0 for key in MUTATION_STAT_KEYS}
    for stats in loaded:
        validate_stats(stats)
        for key in MUTATION_STAT_KEYS:
            if key in stats:
                merged[key] += _count(stats, key)
    return merged


def merge_stats(*args: object, **kwargs: object) -> dict[str, int]:
    """Alias for :func:`merge_shard_stats`."""
    return merge_shard_stats(*args, **kwargs)  # type: ignore[arg-type]


def _merge_main(argv: Sequence[str] | None) -> int:
    parser = argparse.ArgumentParser(description="Merge shard stats and enforce the floor.")
    parser.add_argument("paths", nargs="*", type=Path, help="shard stats files or directories")
    parser.add_argument("--shards", "--shards-dir", dest="shards", type=Path, default=None)
    parser.add_argument("--shard-count", type=int, default=None)
    parser.add_argument("--expected", type=int, default=None)
    args = parser.parse_args(argv)

    files: list[Path] = []
    if args.shards is not None:
        if args.shards.is_file():
            files.append(args.shards)
        elif args.shards.is_dir():
            files.extend(sorted(files_on_disk(args.shards, "*.json")))
        else:
            raise ValueError(f"missing shard stats directory: {args.shards}")
    for path in args.paths:
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(sorted(files_on_disk(path, "*.json")))
        else:
            raise ValueError(f"missing shard stats path: {path}")

    expected = args.shard_count if args.shard_count is not None else args.expected
    try:
        stats_list = []
        for path in files:
            data = json.loads(read_file_text(path))
            if not isinstance(data, dict):
                raise ValueError(f"malformed shard stats {path}: expected a JSON object")
            stats_list.append(data)
        merged = merge_shard_stats(stats_list, expected_count=expected)
        measured = score(merged)
    except (ValueError, FileNotFoundError, OSError, json.JSONDecodeError) as failure:
        print(f"mutation stats merge failed: {failure}; no score was measured", file=sys.stderr)
        return 1
    print(_summary(merged, measured))
    return _verdict(measured)


def _measured(staging: Path, stats_output: Path | None = None) -> int:
    """Run, read the stats, print the measurement and return the verdict exit code."""
    try:
        run_scope(staging)
    except (SystemExit, RuntimeError) as failure:
        print(f"mutmut run failed: {failure}; no score was measured", file=sys.stderr)
        return 1
    try:
        stats = _stats(staging)
    except Exception as failure:  # any CLI refusal or unreadable stats is a failed probe
        print(f"mutmut stats export failed: {failure}; no score was measured", file=sys.stderr)
        return 1
    try:
        measured = score(stats)
    except ValueError as failure:
        print(f"mutmut stats rejected: {failure}; no score was measured", file=sys.stderr)
        return 1
    if stats_output is not None:
        stats_output.parent.mkdir(parents=True, exist_ok=True)
        stats_output.write_text(json.dumps(stats, indent=4) + "\n", encoding="utf-8")
    print(_summary(stats, measured))
    return _verdict(measured)


def _parser() -> argparse.ArgumentParser:
    """The probe's flags: staging, sharding, stats output, and merge."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="leave the staging copy on disk")
    parser.add_argument("--shard-index", type=int, default=None, help="1-based shard index")
    parser.add_argument("--shard-count", type=int, default=None, help="total shard count")
    parser.add_argument("--stats-output", "--stats-out", dest="stats_output", type=Path, default=None)
    parser.add_argument("--merge", dest="merge", nargs="?", const=True, default=None,
                        help="merge shard stats from a path")
    parser.add_argument("--merge-stats", dest="merge_stats", type=Path, default=None,
                        help="directory of shard stats")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    if args.merge is not None or args.merge_stats is not None:
        merge_path = args.merge_stats
        if merge_path is None and isinstance(args.merge, (str, Path)):
            merge_path = Path(args.merge)
        merge_argv: list[str] = []
        if merge_path is not None:
            merge_argv.append(str(merge_path))
        if args.shard_count is not None:
            merge_argv.extend(["--shard-count", str(args.shard_count)])
        return _merge_main(merge_argv)

    if (args.shard_index is None) != (args.shard_count is None):
        print("shard mode requires both --shard-index and --shard-count", file=sys.stderr)
        return 1
    if args.shard_index is not None and args.shard_count is not None:
        _validate_shard(args.shard_index, args.shard_count)

    root = Path(REPO_ROOT)
    scope = mutation_scope(root)
    member, source, tests = scope
    print(f"mutation scope: {member} ({source}; tests {tests})")
    if args.shard_index is not None:
        print(f"mutation shard: {args.shard_index}/{args.shard_count}")
    staging = stage(root, scope, shard_index=args.shard_index, shard_count=args.shard_count)
    stats_output = args.stats_output
    if stats_output is None:
        stats_output = Path("mutmut-cicd-stats.json")
    try:
        return _measured(staging, stats_output)
    finally:
        if not args.keep:
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())


# Aliases for alternate naming used by callers and tests.
partition_source_files = partition_paths
shard_source_files = partition_paths
partition_mutants = partition_paths
shard_paths = partition_paths
merge_shard_stat_files = merge_shard_stats
