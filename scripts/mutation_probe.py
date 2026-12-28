"""Stage one member as ``src/`` and score its mutants against a pinned floor."""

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

from scripts.mutation_probe_logic import MUTATION_STAT_KEYS as MUTATION_STAT_KEYS
from scripts.mutation_probe_logic import (
    MUTMUT_RUN_ARGS,
    MUTMUT_STATS_ARGS,
    SCORE_FLOOR,
    STAGING_SOURCE_DIR,
    _only_mutate_patterns,
    _validated_shard,
    considered_mutants,
    merge_shard_stats,
    mutation_source_files,
    partition_paths,
    score,
)
from scripts.mutation_probe_logic import REQUIRED_STAT_KEYS as REQUIRED_STAT_KEYS
from scripts.mutation_probe_logic import STATS_RELATIVE as STATS_RELATIVE
from scripts.mutation_probe_logic import _count as _count
from scripts.mutation_probe_logic import _shard_identity as _shard_identity
from scripts.mutation_probe_logic import merge_stats as merge_stats
from scripts.mutation_probe_logic import shard_index_for_path as shard_index_for_path
from scripts.mutation_probe_logic import validate_stats as validate_stats
from scripts.walk_primitives import discovered_files, files_on_disk, read_file_text
from utils.paths import REPO_ROOT, uv_workspace_members, workspace_package_dirs


def workspace_members(root: Path) -> tuple[Path, ...]:
    """Every member directory the root manifest declares, sorted by path."""
    if not uv_workspace_members(root):
        raise ValueError(f"{root / 'pyproject.toml'}: [tool.uv.workspace] declares no member globs")
    return tuple(sorted(path for member, path in workspace_package_dirs(root).items() if member != "."))


def _source_lines(directory: Path) -> int:
    """Line count of one directory's python sources, read through the door."""
    return sum(len(read_file_text(path).splitlines()) for path in files_on_disk(directory, "*.py"))


def mutation_scope(root: Path) -> tuple[str, str, str]:
    """The smallest member owning both ``src/`` and a ``tests/`` home, as paths."""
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


def _mirror(root: Path, staging: Path) -> None:
    """Copy every tracked file into ``staging``: the selected tests read the repo's shape."""
    for source in discovered_files(root, "*"):
        target = staging / source.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _top_level_entries(directory: Path) -> list[str]:
    """Root entries mutmut must copy alongside ``src`` (``tests/`` lives there)."""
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
    """The root pytest.ini's own settings with ``testpaths`` narrowed to the staged tests."""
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
        _validated_shard(shard_index, shard_count)
        files = mutation_source_files(root, scope)
        shard_files = partition_paths(files, shard_index, shard_count)
        if not shard_files:
            raise ValueError(
                f"shard {shard_index}/{shard_count} selected no source files; "
                "refusing to mutate the whole scope"
            )
        only_mutate = _only_mutate_patterns(scope, shard_files, root)
    _member, source, tests = scope
    manifest = root / "pyproject.toml"
    if "[tool.mutmut]" in read_file_text(manifest):
        raise ValueError(f"{manifest}: already declares [tool.mutmut]; the probe owns this scope")
    staging = Path(tempfile.mkdtemp(prefix="crawlutron-mutmut-"))
    _mirror(root, staging)
    shutil.copytree(root / source, staging / STAGING_SOURCE_DIR, dirs_exist_ok=True)
    staged_manifest = staging / "pyproject.toml"
    staged_manifest.write_text(
        read_file_text(staged_manifest) + _mutmut_config(staging, tests, only_mutate), encoding="utf-8"
    )
    (staging / "pytest.ini").write_text(_staged_pytest_ini(root, tests), encoding="utf-8")
    return staging


def mutmut_cli(staging: Path, argv: Sequence[str]) -> None:
    """Run the staged mutmut CLI in place so its relative paths and stats land in ``staging``."""
    from collections.abc import Callable
    from typing import cast

    import mutmut.__main__

    climain = cast(Callable[[Sequence[str]], None], mutmut.__main__.__dict__["climain"])
    previous = Path.cwd()
    os.chdir(staging)
    try:
        climain(argv)
    finally:
        os.chdir(previous)


def run_scope(staging: Path, mutant_names: Sequence[str] = ()) -> None:
    """Score every mutant in the staged scope; a CLI refusal raises instead of scoring."""
    argv: list[str] = list(MUTMUT_RUN_ARGS)
    argv.extend(mutant_names)
    mutmut_cli(staging, argv)


def _stats(staging: Path) -> dict[str, object]:
    """The stats mutmut wrote for the run; a refusal or a missing file is a failed measurement."""
    mutmut_cli(staging, MUTMUT_STATS_ARGS)
    stats_path = staging / STATS_RELATIVE
    if not stats_path.is_file():
        raise FileNotFoundError(f"mutmut wrote no stats file: {stats_path}")
    stats = json.loads(read_file_text(stats_path))
    if not isinstance(stats, dict):
        raise ValueError(f"{stats_path}: stats are not a JSON object")
    return stats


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


def _merge_main(argv: Sequence[str] | None) -> int:
    parser = argparse.ArgumentParser(description="Merge shard stats and enforce the floor.")
    parser.add_argument("paths", nargs="*", type=Path, help="shard stats files or directories")
    parser.add_argument("--shards", "--shards-dir", dest="shards", type=Path, default=None)
    parser.add_argument("--shard-count", type=int, default=None)
    parser.add_argument("--expected", type=int, default=None)
    args = parser.parse_args(argv)

    expected = args.shard_count if args.shard_count is not None else args.expected
    try:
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


def _measured(
    staging: Path,
    stats_output: Path | None = None,
    *,
    shard_index: int | None = None,
    shard_count: int | None = None,
) -> int:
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
        payload = dict(stats)
        if shard_index is not None and shard_count is not None:
            payload["shard_index"] = shard_index
            payload["shard_count"] = shard_count
        stats_output.parent.mkdir(parents=True, exist_ok=True)
        stats_output.write_text(json.dumps(payload, indent=4) + "\n", encoding="utf-8")
    print(_summary(stats, measured))
    return _verdict(measured)


def _parse_shard_arg(raw: str | None, name: str) -> int | None:
    """Parse a shard CLI argument as an integer, or refuse it by name."""
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None


def _parser() -> argparse.ArgumentParser:
    """The probe's flags: staging, sharding, stats output, and merge."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="leave the staging copy on disk")
    parser.add_argument("--shard-index", default=None, help="1-based shard index")
    parser.add_argument("--shard-count", default=None, help="total shard count")
    parser.add_argument("--stats-output", "--stats-out", dest="stats_output", type=Path, default=None)
    parser.add_argument(
        "--merge", dest="merge", nargs="?", const=True, default=None, help="merge shard stats from a path"
    )
    parser.add_argument(
        "--merge-stats", dest="merge_stats", type=Path, default=None, help="directory of shard stats"
    )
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

    try:
        shard_index = _parse_shard_arg(args.shard_index, "--shard-index")
        shard_count = _parse_shard_arg(args.shard_count, "--shard-count")
        if (shard_index is None) != (shard_count is None):
            raise ValueError("shard mode requires both --shard-index and --shard-count")
        if shard_index is not None and shard_count is not None:
            _validated_shard(shard_index, shard_count)

        root = Path(REPO_ROOT)
        scope = mutation_scope(root)
        member, source, tests = scope
        print(f"mutation scope: {member} ({source}; tests {tests})")
        if shard_index is not None:
            print(f"mutation shard: {shard_index}/{shard_count}")
        staging = stage(root, scope, shard_index=shard_index, shard_count=shard_count)
    except (ValueError, FileNotFoundError, OSError, json.JSONDecodeError) as failure:
        print(f"mutation probe failed: {failure}; no score was measured", file=sys.stderr)
        return 1
    try:
        return _measured(staging, args.stats_output, shard_index=shard_index, shard_count=shard_count)
    finally:
        if not args.keep:
            shutil.rmtree(staging, ignore_errors=True)


# Compatibility aliases used by tests/callers.
partition_source_files = partition_paths
shard_source_files = partition_paths
partition_mutants = partition_paths
shard_paths = partition_paths
merge_shard_stat_files = merge_shard_stats


if __name__ == "__main__":
    raise SystemExit(main())
