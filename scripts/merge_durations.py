"""Union the four shard duration stores over the restored canonical base.

A shard file is the base plus that shard's fresh timings, so the union is the
base plus every fresh timing, and a fresh measurement wins.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from scripts.walk_primitives import discovered_files, read_file_text

SHARD_GLOB = "*/.test_durations"


def _is_duration(value: object) -> bool:
    """A measured duration: real, finite and non-negative.

    json accepts NaN, Infinity and 1e999, and true is an int subclass that
    would sort as 1s, so the shape check is the guard, not a formality.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value >= 0


def _mapping(path: Path, parsed: object) -> dict[str, float]:
    if not isinstance(parsed, Mapping):
        raise ValueError(f"{path}: not a mapping of node id to seconds")
    store: dict[str, float] = {}
    for nodeid, seconds in parsed.items():
        if not isinstance(nodeid, str) or not _is_duration(seconds):
            raise ValueError(f"{path}: {nodeid!r} has a non-duration value {seconds!r}")
        store[nodeid] = float(seconds)
    return store


def load_store(path: Path) -> dict[str, float]:
    """One store as a mapping; a missing path is a cold cache, not a refusal."""
    try:
        raw = read_file_text(path)
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError as error:
        raise ValueError(f"{path}: not UTF-8: {error}") from error
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: not JSON: {error}") from error
    return _mapping(path, parsed)


def _shard_number(path: Path) -> int:
    suffix = path.parent.name.rsplit("-", 1)[-1]
    if not suffix.isdigit():
        raise ValueError(f"{path.parent}: not a numbered shard artifact")
    return int(suffix)


def shard_store_paths(directory: Path) -> list[Path]:
    """Every shard store under ``directory``, numbered contiguously from 1.

    A gap is refused by name; a missing LAST shard is invisible without a
    declared count, and is benign for selection because the base keeps its ids.
    """
    paths = sorted(discovered_files(directory, SHARD_GLOB))
    if not paths:
        raise ValueError(f"{directory}: no shard duration stores")
    numbers = sorted(_shard_number(path) for path in paths)
    expected = list(range(1, len(numbers) + 1))
    if numbers != expected:
        missing = sorted(set(expected) - set(numbers))
        raise ValueError(f"{directory}: shard stores are not 1..N: {numbers}, missing {missing}")
    return paths


def merge(base: Mapping[str, float], groups: Sequence[Mapping[str, float]]) -> dict[str, float]:
    """The base unioned with every group; a group's fresh measurement wins."""
    merged = dict(base)
    for group in groups:
        merged.update(group)
    return merged


def union(base: Mapping[str, float], groups: Sequence[Mapping[str, float]]) -> dict[str, float]:
    """A union can only grow: a shrink means the merge dropped restored ids."""
    merged = merge(base, groups)
    if len(merged) < len(base):
        raise ValueError(f"union shrank the base: {len(merged)} < {len(base)}")
    return merged


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="restored canonical store")
    parser.add_argument("--shards", type=Path, required=True, help="downloaded shard artifact dir")
    parser.add_argument("--out", type=Path, required=True, help="where the union is written")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        base = load_store(args.base)
        groups = [load_store(path) for path in shard_store_paths(args.shards)]
        merged = union(base, groups)
    except ValueError as error:
        print(f"merge_durations: refusing: {error}", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(merged, sort_keys=True, indent=4) + "\n", encoding="utf-8")
    print(f"merged {len(merged)} durations from {len(groups)} shard stores over {len(base)} base entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
