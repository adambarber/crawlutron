"""Assert the battery shards' JUnit union is exactly the collected suite.

The door judges one shard at a time; this judges their union: an id in two
shards is an overlap, an id in none is a gap, and both mean the split diverged.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from lxml import etree

from scripts.junit_xml import parsed, testcases
from scripts.walk_primitives import discovered_files, read_file_text

DISAGREE = "shards-disagree"
MISSING = "missing-tests"
TOTAL = "total-mismatch"
OK = "shards-partition"
FAILURES = frozenset({DISAGREE, MISSING, TOTAL})


def junit_identity(nodeid: str) -> str:
    """The ``classname::name`` identity pytest's junit report gives a node id."""
    path, _, tail = nodeid.partition("::")
    tail, bracket, params = tail.partition("[")
    names = tail.split("::")
    if bracket:
        names[-1] += f"[{params}"
    classname = ".".join([path.replace("/", ".").removesuffix(".py"), *names[:-1]])
    return f"{classname}::{names[-1]}"


# The only non-node-id lines pytest -q --collect-only writes: the closing summary.
_SUMMARY = re.compile(r"^(?:no tests collected|\d+(?:/\d+)? tests? collected)")


def read_collected(path: Path) -> Counter[str]:
    """The collected inventory: one node id per line, pytest's summary line recognized."""
    lines = [line.strip() for line in read_file_text(path).splitlines() if line.strip()]
    nodeids = [line for line in lines if not _SUMMARY.match(line)]
    for line in nodeids:
        if "::" not in line:
            raise ValueError(f"{path}: not a collected node id: {line!r}")
    if not nodeids:
        raise ValueError(f"{path}: no collected node ids")
    return Counter(junit_identity(line) for line in nodeids)


def read_junit(directory: Path) -> Counter[str]:
    """Every testcase across the shard worker files, counted by identity."""
    files = sorted(discovered_files(directory, "junit-*.xml"))
    if not files:
        raise ValueError(f"{directory}: no junit files")
    counts: Counter[str] = Counter()
    for path in files:
        for case in testcases(parsed(path)):
            classname, name = case.get("classname", ""), case.get("name", "")
            if not classname:
                raise ValueError(f"{path.name}: testcase {name!r} has no classname")
            counts[f"{classname}::{name}"] += 1
    return counts


def verdicts(expected: Mapping[str, int], counts: Mapping[str, int]) -> list[str]:
    """One verdict per divergence; the quiet verdict means union equals collection."""
    over = sorted(identity for identity, count in counts.items() if count > expected.get(identity, 0))
    absent = sorted(identity for identity, count in expected.items() if counts.get(identity, 0) < count)
    lines: list[str] = []
    if over:
        lines.append(f"{DISAGREE}: {len(over)} ids ran more often than collected, e.g. {over[:3]}")
    if absent:
        lines.append(f"{MISSING}: {len(absent)} collected ids ran in no shard, e.g. {absent[:3]}")
    total, wanted = sum(counts.values()), sum(expected.values())
    if total != wanted:
        lines.append(f"{TOTAL}: {total} junit cases for {wanted} collected ids")
    if not lines:
        lines.append(f"{OK}: {wanted} ids, each ran exactly once across the shards")
    return lines


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m scripts.shard_union <junit-dir> <collected-ids>", file=sys.stderr)
        return 2
    try:
        expected = read_collected(Path(args[1]))
        counts = read_junit(Path(args[0]))
    except (OSError, ValueError, etree.XMLSyntaxError) as error:
        print(f"shard_union: refusing: {error}", file=sys.stderr)
        return 1
    lines = verdicts(expected, counts)
    for line in lines:
        print(line)
    return 1 if any(line.split(":", 1)[0] in FAILURES for line in lines) else 0


if __name__ == "__main__":
    raise SystemExit(main())
