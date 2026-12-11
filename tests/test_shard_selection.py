"""The shard split sees one canonical order; the run keeps its randomized one."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Protocol, cast

import pytest

from tests._shard_selection import pytest_collection_modifyitems as select_for_the_split
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT

#: Two same-named functions per module: ``str(item)`` is ``<Function name>``, so
#: these tie in the split's first sort and only the incoming order separates them.
NAMES = tuple(f"test_case_{number}" for number in range(8))
MODULES = ("test_alpha.py", "test_beta.py")
#: Measured over seeds 1000..1019: without the hook 100 of 190 pairs disagree, a
#: coin flip per pair, so this pair is fixed on evidence rather than luck.
SEEDS = ("1000", "1001")

WITH_HOOK = (
    "from tests._shard_selection import pytest_collection_modifyitems as pytest_collection_modifyitems\n"
)
WITHOUT_HOOK = ""
#: The same hook with the order reversed: a wrong canonical order must move the shard.
REVERSED_HOOK = (
    "import pytest\n"
    "@pytest.hookimpl(wrapper=True, trylast=True)\n"
    "def pytest_collection_modifyitems(config, items):\n"
    "    randomized = {item.nodeid: position for position, item in enumerate(items)}\n"
    "    items.sort(key=lambda item: item.nodeid, reverse=True)\n"
    "    yield\n"
    "    items.sort(key=lambda item: randomized[item.nodeid])\n"
)


@dataclasses.dataclass(frozen=True)
class _Item:
    """The only item surface the hook reads."""

    nodeid: str


@dataclasses.dataclass(frozen=True)
class _Option:
    splits: int | None


@dataclasses.dataclass(frozen=True)
class _Config:
    option: _Option


class _OptionProtocol(Protocol):
    @property
    def splits(self) -> int | None: ...


class _ConfigProtocol(Protocol):
    @property
    def option(self) -> _OptionProtocol: ...


_Hook = Callable[[_ConfigProtocol, list[_Item]], Generator[None, None, None]]


def _drive(splits: int | None, items: list[_Item]) -> Generator[None, None, None]:
    """Run the hook with the minimal config and item surface it reads."""
    return cast(_Hook, select_for_the_split)(_Config(_Option(splits)), items)


def _shuffled() -> list[_Item]:
    """The order a randomized run hands over: neither module- nor name-sorted."""
    nodeids = [f"{module}::{name}" for module in MODULES for name in NAMES]
    return [_Item(nodeid) for nodeid in reversed(nodeids)]


def _order(items: list[_Item]) -> list[str]:
    return [item.nodeid for item in items]


# The gate's effect is only visible mid-hook: the restore makes the final order
# identical either way, so this is judged at the yield, not from the outside.
def test_a_plain_run_is_handed_its_items_untouched() -> None:
    """No --splits: the hook must not even sort the items on the way through."""
    items = _shuffled()
    incoming = _order(items)
    hook = _drive(None, items)
    next(hook)
    assert _order(items) == incoming
    with pytest.raises(StopIteration):
        next(hook)


def test_the_split_sees_the_canonical_order_and_the_run_gets_its_own_back() -> None:
    """At the split the items are node-id sorted; after it the incoming order returns."""
    items = _shuffled()
    incoming = _order(items)
    assert incoming != sorted(incoming)
    hook = _drive(4, items)
    next(hook)
    assert _order(items) == sorted(incoming)
    with pytest.raises(StopIteration):
        next(hook)
    assert _order(items) == incoming


def test_the_hook_only_permutes_the_items() -> None:
    """A dropped or duplicated item would still look sorted."""
    items = _shuffled()
    hook = _drive(4, items)
    next(hook)
    assert sorted(_order(items)) == sorted(_order(_shuffled()))
    next(hook, None)


def test_an_empty_collection_passes_through() -> None:
    """Nothing to sort, nothing to restore."""
    items: list[_Item] = []
    hook = _drive(4, items)
    next(hook)
    assert items == []
    with pytest.raises(StopIteration):
        next(hook)


def test_a_single_item_is_its_own_partition() -> None:
    """The boundary of the sort: one item is already canonical and already restored."""
    items = [_Item("test_alpha.py::test_case_0")]
    hook = _drive(2, items)
    next(hook)
    assert _order(items) == ["test_alpha.py::test_case_0"]
    next(hook, None)
    assert _order(items) == ["test_alpha.py::test_case_0"]


def _selection(
    tmp_path: Path,
    seed: str,
    conftest_text: str,
    splits: str = "2",
    group: str = "1",
    store: dict[str, float] | None = None,
) -> list[str]:
    """Run one group of a split on a fresh tree and return its selected ids, in run order."""
    tree = tmp_path / f"seed-{seed}-hook-{len(conftest_text)}-{splits}-{group}-{store is not None}"
    tree.mkdir()
    for module in MODULES:
        body = "\n".join(f"def {name}():\n    pass\n" for name in NAMES)
        (tree / module).write_text(body, encoding="utf-8")
    if store is not None:
        (tree / ".test_durations").write_text(json.dumps(store), encoding="utf-8")
    (tree / "conftest.py").write_text(conftest_text, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if key != "PYTEST_ADDOPTS"}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (env.get("PYTHONPATH"), str(REPO_ROOT))))
    completed = run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            f"--randomly-seed={seed}",
            "--splits",
            splits,
            "--group",
            group,
            "--splitting-algorithm",
            "least_duration",
            "-p",
            "no:cacheprovider",
        ],
        cwd=tree,
        env=env,
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    selected = [line.strip() for line in completed.stdout.splitlines() if "::" in line]
    assert selected, output
    return selected


@pytest.mark.parametrize(
    ("conftest_text", "same"),
    [(WITH_HOOK, True), (WITHOUT_HOOK, False)],
    ids=["canonical-order-partitions", "without-it-the-orders-disagree"],
)
def test_two_random_orders_select_the_same_shard(tmp_path: Path, conftest_text: str, same: bool) -> None:
    """The no-hook row is the control: it proves the probe can see the defect at all."""
    first = _selection(tmp_path, SEEDS[0], conftest_text)
    second = _selection(tmp_path, SEEDS[1], conftest_text)
    # The selected SET is the partition; the run order inside it stays randomized.
    assert (sorted(first) == sorted(second)) is same


def test_a_reversed_canonical_order_moves_the_shard(tmp_path: Path) -> None:
    """The control that cannot get lucky: any wrong order must change the partition."""
    canonical = sorted(_selection(tmp_path, SEEDS[0], WITH_HOOK))
    reversed_order = sorted(_selection(tmp_path, SEEDS[0], REVERSED_HOOK))
    assert canonical != reversed_order


def test_the_run_keeps_the_random_order_the_split_was_computed_from(tmp_path: Path) -> None:
    """One group means everything is selected, so the order alone is left to compare."""
    with_hook = _selection(tmp_path, SEEDS[0], WITH_HOOK, splits="1")
    without_hook = _selection(tmp_path, SEEDS[0], WITHOUT_HOOK, splits="1")
    assert without_hook != sorted(without_hook)  # the run order really is randomized
    assert with_hook == without_hook


def test_the_groups_partition_the_collection(tmp_path: Path) -> None:
    """Union and disjointness: a mutant that breaks only group 2 must still red."""
    seed = SEEDS[0]
    whole = set(_selection(tmp_path, seed, WITH_HOOK, splits="1"))
    first = set(_selection(tmp_path, seed, WITH_HOOK, group="1"))
    second = set(_selection(tmp_path, seed, WITH_HOOK, group="2"))
    assert first | second == whole
    assert not first & second
    assert len(first) + len(second) == len(whole)


#: Distinct weights, one per id, so no tie can make the assignment order-dependent.
_WEIGHTS = (500.0, 100.0, 50.0, 20.0, 7.0, 5.0, 3.0, 2.0, 1.5, 1.2, 1.1, 1.05, 1.01, 1.001, 1.0005, 0.5)


def _weighted_store() -> dict[str, float]:
    nodeids = [f"{module}::{name}" for module in MODULES for name in NAMES]
    return dict(zip(nodeids, _WEIGHTS, strict=True))


def test_duration_weighting_survives_the_sort(tmp_path: Path) -> None:
    """The sort must not flatten the weights: the 500s outlier keeps a group alone."""
    store = _weighted_store()
    with_hook = _selection(tmp_path, SEEDS[0], WITH_HOOK, store=store)
    without_hook = _selection(tmp_path, SEEDS[0], WITHOUT_HOOK, store=store)
    assert with_hook == without_hook
    assert with_hook == ["test_alpha.py::test_case_0"]  # the sole 500s item
