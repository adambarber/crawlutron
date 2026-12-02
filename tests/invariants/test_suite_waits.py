"""No test waits on a task without a deadline: an unbounded wait hangs the suite
instead of failing it, so the hang guard has to be a wait the body REACHES."""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import offender_at
from tests.invariants._clock_family import suite_trees
from tests.rules import Bites, Registry, Rule, Silent

_TESTS_ROOT = REPO_ROOT / "tests"

#: The ``asyncio`` names whose ``wait`` waits unbounded unless a deadline is passed.
_ASYNCIO_MODULES = frozenset({"asyncio"})


def _unbounded_wait_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Every ``asyncio.wait`` call in ``tree`` with no ``timeout=``: the call blocks until the wait condition
    is met, so a task that never finishes hangs the suite rather than failing a named assertion."""
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "wait"):
            continue
        owner = node.func.value
        if not (isinstance(owner, ast.Name) and owner.id in _ASYNCIO_MODULES):
            continue
        if any(keyword.arg == "timeout" for keyword in node.keywords):
            continue
        offenders.append(
            offender_at(
                path,
                node,
                "asyncio.wait with no timeout: a stalled task hangs the suite instead of "
                "failing. Wait on task.done inside tests/_clocks.py's guard, or pass timeout=",
            )
        )
    return offenders


SUITE_WAITS_ARE_BOUNDED = Rule(
    name="suite-waits-are-bounded",
    find=_unbounded_wait_offenders,
    scope=lambda *, exclude: suite_trees(),
    summary=(
        "a test-tree asyncio.wait passes a timeout: the hang guard must fire on the "
        "exact stall the test creates, and an unbounded wait never returns to it"
    ),
    proof_path=_TESTS_ROOT / "api" / "_synthetic_unbounded_wait.py",
    bite=lambda: (
        Bites(
            "import asyncio\n\nasync def test_waits(task):\n    await asyncio.wait({task})\n",
            "asyncio.wait with no timeout",
        ),
        # The FIRST_COMPLETED spelling is the same block: a return_when condition
        # only lowers how often the wait returns, never bounds how long it takes.
        Bites(
            "import asyncio\n\n"
            "async def test_waits(tasks):\n"
            "    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)\n",
            "asyncio.wait with no timeout",
        ),
    ),
    clean=lambda: (
        Silent(
            "import asyncio\n\n"
            "async def test_waits(runner):\n"
            "    await asyncio.wait({runner}, timeout=30.0)\n",
            at=_TESTS_ROOT / "api" / "_synthetic_bounded_wait.py",
        ),
        # A lookalike that is not asyncio's wait: the attribute name alone is not the law.
        Silent(
            "import queue\n\ndef test_waits(q):\n    return q.wait()\n",
            at=_TESTS_ROOT / "api" / "_synthetic_other_wait.py",
        ),
    ),
)

RULES = Registry((SUITE_WAITS_ARE_BOUNDED,))


def test_suite_waits_are_bounded():
    """No test-tree wait on a task is unbounded."""
    RULES.check_all_clean()


def test_suite_waits_are_bounded_rule_has_working_bite() -> None:
    RULES.check_all_bite()
