"""The shard split sees one canonical order; the run keeps its randomized one."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT

#: Two same-named functions per module: ``str(item)`` is ``<Function name>``, so
#: these tie in the split's first sort and only the incoming order separates them.
NAMES = tuple(f"test_case_{number}" for number in range(8))
MODULES = ("test_alpha.py", "test_beta.py")
SEEDS = ("1234", "5678")

WITH_HOOK = (
    "from tests._shard_selection import pytest_collection_modifyitems as pytest_collection_modifyitems\n"
)
WITHOUT_HOOK = ""


def _selection(
    tmp_path: Path, seed: str, conftest_text: str, splits: str = "2", group: str = "1"
) -> list[str]:
    """Run one group of a split on a fresh tree and return its selected ids, in run order."""
    tree = tmp_path / f"seed-{seed}-hook-{len(conftest_text)}-{splits}-{group}"
    tree.mkdir()
    for module in MODULES:
        body = "\n".join(f"def {name}():\n    pass\n" for name in NAMES)
        (tree / module).write_text(body, encoding="utf-8")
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


def test_the_run_keeps_the_random_order_the_split_was_computed_from(tmp_path: Path) -> None:
    """One group means everything is selected, so the order alone is left to compare."""
    with_hook = _selection(tmp_path, SEEDS[0], WITH_HOOK, splits="1")
    without_hook = _selection(tmp_path, SEEDS[0], WITHOUT_HOOK, splits="1")
    assert without_hook != sorted(without_hook)  # the run order really is randomized
    assert with_hook == without_hook
