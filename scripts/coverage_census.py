"""Census the downloaded coverage data before `coverage combine` measures it.

Combine reads only the files present: a lost shard shrinks the denominator and
can raise the percentage, so this door refuses anything but the promised set.
"""

from __future__ import annotations

import argparse
import itertools
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml

from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT, files_matching

DATA_PREFIX = ".coverage."
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
COVERAGE_ARTIFACT_PREFIX = "coverage-data-"
BATTERY_ARTIFACT = "coverage-data-battery-*"
#: The download guards ci.yml uses today, matched exactly: a reworded guard is unknown.
UNCONDITIONAL = "${{ always() }}"
REAL_PBKDF2_GUARD = "${{ always() && needs.changes.outputs.real-pbkdf2 == 'true' }}"
TEST_BROWSER_GUARD = "${{ always() && needs.test-browser.result != 'skipped' }}"
#: Coverage artifact -> the job name in COVERAGE_FILE, from the run-tests door
#: (``.coverage.${{ github.job }}$suffix``; the battery suffix is its shard).
ARTIFACT_STEMS = {
    BATTERY_ARTIFACT: "battery",
    "coverage-data-real-pbkdf2": "real-pbkdf2",
    "coverage-data-test-browser": "test-browser",
}


def _mapping(parent: Mapping[str, object], key: str) -> Mapping[str, object]:
    """One nested workflow mapping, refused by name when it is absent."""
    value = parent.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"ci.yml has no mapping at {key!r}")
    return {str(name): item for name, item in value.items()}


def read_document(path: Path = CI_WORKFLOW) -> Mapping[str, object]:
    """ci.yml as a mapping, read through the sanctioned file door."""
    loaded = yaml.safe_load(read_file_text(path))
    if not isinstance(loaded, dict):
        raise ValueError(f"{path.name} is not a workflow mapping")
    return {str(name): item for name, item in loaded.items()}


def _runs_combine(step: Mapping[str, object]) -> bool:
    """Whether one step's shell really invokes ``coverage combine``."""
    run = step.get("run")
    if not isinstance(run, str):
        return False
    tokens = shlex.split(run, comments=True)
    return any(pair == ("coverage", "combine") for pair in itertools.pairwise(tokens))


def _downloads(steps: Sequence[Mapping[str, object]]) -> dict[str, str]:
    """Coverage-data artifact name -> its download guard, for one job's steps."""
    found: dict[str, str] = {}
    for step in steps:
        uses = step.get("uses")
        if not isinstance(uses, str) or "download-artifact" not in uses:
            continue
        inputs = step.get("with")
        if not isinstance(inputs, dict):
            continue
        name = inputs.get("name") or inputs.get("pattern")
        if not isinstance(name, str) or not name.startswith(COVERAGE_ARTIFACT_PREFIX):
            continue
        guard = step.get("if")
        found[name] = guard if isinstance(guard, str) else UNCONDITIONAL
    return found


def coverage_downloads(document: Mapping[str, object]) -> dict[str, str]:
    """Coverage-data artifact name -> guard, from the job that combines them."""
    for job in _mapping(document, "jobs").values():
        steps = job.get("steps") if isinstance(job, dict) else None
        if not isinstance(steps, list):
            continue
        records = [step for step in steps if isinstance(step, dict)]
        if not any(_runs_combine(step) for step in records):
            continue
        found = _downloads(records)
        if not found:
            raise ValueError("the combining job downloads no coverage data")
        return found
    raise ValueError("no CI job combines coverage data")


def battery_shards(document: Mapping[str, object]) -> tuple[str, ...]:
    """The battery's shard names, refused unless the matrix is exactly 1..N."""
    battery = _mapping(_mapping(document, "jobs"), "battery")
    matrix = _mapping(_mapping(battery, "strategy"), "matrix")
    declared = matrix.get("shard")
    if not isinstance(declared, list) or not declared:
        raise ValueError("the battery matrix declares no shard list")
    names = tuple(str(shard) for shard in declared)
    contiguous = tuple(str(number) for number in range(1, len(names) + 1))
    if names != contiguous:
        raise ValueError(
            f"battery shards {list(names)} are not 1..N: a gap or a duplicate splits "
            "the coverage names from the run count"
        )
    return names


def _admits(guard: str, decisions: Mapping[str, str]) -> bool | None:
    """Whether one guard lets its download run, or None when it is outside the vocabulary."""
    if guard == UNCONDITIONAL:
        return True
    if guard == REAL_PBKDF2_GUARD:
        return decisions["real-pbkdf2"] == "true"
    if guard == TEST_BROWSER_GUARD:
        return decisions["test-browser"] != "skipped"
    return None


def promised_files(
    downloads: Mapping[str, str], shards: Sequence[str], decisions: Mapping[str, str]
) -> tuple[tuple[str, ...], list[str]]:
    """Every data file the admitted downloads promise, and the vocabulary refusals."""
    promised: set[str] = set()
    refusals: list[str] = []
    for artifact, guard in sorted(downloads.items()):
        stem = ARTIFACT_STEMS.get(artifact)
        if stem is None:
            refusals.append(f"unknown coverage artifact {artifact!r} (guard {guard!r})")
            continue
        admitted = _admits(guard, decisions)
        if admitted is None:
            refusals.append(f"unknown guard {guard!r} on {artifact!r}: extend the census vocabulary")
        elif admitted:
            suffixes = [f"{stem}-{shard}" for shard in shards] if artifact == BATTERY_ARTIFACT else [stem]
            promised.update(f"{DATA_PREFIX}{suffix}" for suffix in suffixes)
    for artifact in sorted(set(ARTIFACT_STEMS) - set(downloads)):
        refusals.append(f"stale census vocabulary {artifact!r}: the workflow downloads no such artifact")
    return tuple(sorted(promised)), refusals


def file_refusals(promised: Sequence[str], present: Sequence[str]) -> list[str]:
    """Every promised file absent from ``present``, and every present file nothing promises.

    Names, never counts: a merged duplicate artifact leaves the count intact while
    erasing a name, so a count comparison would pass over exactly that data loss.
    """
    expected, seen = set(promised), set(present)
    return [f"missing coverage data {name}" for name in sorted(expected - seen)] + [
        f"unexpected coverage data {name} (no download guard admits it)" for name in sorted(seen - expected)
    ]


def present_files(root: Path) -> tuple[str, ...]:
    """The data files combine would read under ``root``; journals are excluded as it excludes them."""
    return tuple(
        sorted(
            path.name
            for path in files_matching(root, f"{DATA_PREFIX}*")
            if not path.name.endswith("-journal")
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Census the downloaded data: exit 1 with every refusal, 0 only on the exact promise."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("--real-pbkdf2", default="false", help="needs.changes.outputs.real-pbkdf2")
    parser.add_argument("--test-browser", default="skipped", help="needs.test-browser.result")
    parser.add_argument("--data-dir", type=Path, default=REPO_ROOT, help="where the downloads landed")
    args = parser.parse_args(argv)
    decisions = {"real-pbkdf2": args.real_pbkdf2, "test-browser": args.test_browser}
    try:
        document = read_document(CI_WORKFLOW)
        promised, vocabulary_refusals = promised_files(
            coverage_downloads(document), battery_shards(document), decisions
        )
    except ValueError as problem:
        print(f"coverage census: {problem}", file=sys.stderr)
        return 1
    present = present_files(args.data_dir)
    refusals = vocabulary_refusals or file_refusals(promised, present)
    for refusal in refusals:
        print(f"coverage census: {refusal}", file=sys.stderr)
    if refusals:
        return 1
    print(f"coverage census: {len(present)} data files match the {len(promised)} promised")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
