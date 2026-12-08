"""The battery's shard split: order-independent, contiguous, and derived from the matrix."""

from __future__ import annotations

from tests.chokepoint_paths import REPO_ROOT
from tests.workflows._model import parse_document

CI_PATH = REPO_ROOT / ".github/workflows/ci.yml"
ACTION_PATH = REPO_ROOT / ".github/actions/run-tests/action.yml"


def _document(path):
    document, _ = parse_document(path)
    assert isinstance(document, dict)
    return document


def test_the_battery_shards_use_the_order_independent_split() -> None:
    """pytest-split's default chunks the RANDOMIZED order: shards overlap and miss.

    Measured: default 12178 slots (dupes+gaps); least_duration 4x2740 disjoint, stable.
    """
    battery = _document(CI_PATH)["jobs"]["battery"]
    strategy = battery["strategy"]
    assert strategy["fail-fast"] is False
    shards = strategy["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1)), f"shards must be 1..N with no gap: {shards}"
    door = next(step for step in battery["steps"] if "run-tests" in str(step.get("uses") or ""))
    assert door["with"]["shard"] == "${{ matrix.shard }}"
    assert door["with"]["splits"] == "${{ strategy.job-total }}"
    action = _document(ACTION_PATH)
    run = next(str(step["run"]) for step in action["runs"]["steps"] if step.get("name") == "Run pytest")
    assert "--splitting-algorithm least_duration" in run
