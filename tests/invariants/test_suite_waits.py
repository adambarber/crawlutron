"""No test waits on a task without a deadline: an unbounded wait hangs the suite
instead of failing it, so the hang guard has to be a wait the body REACHES."""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import offender_at
from tests.invariants._clock_family import dotted_name, from_imports, module_roots, suite_trees
from tests.rules import Bites, Registry, Rule, Silent

_TESTS_ROOT = REPO_ROOT / "tests"
_SUITE_PATHS = tuple(path for path, _ in suite_trees())

#: The module whose ``wait`` waits forever without a deadline, and the member this rule bounds.
_ASYNCIO = "asyncio"
_ASYNCIO_MODULES = frozenset({_ASYNCIO})
_WAIT_MEMBER = frozenset({"wait"})


def _wait_names(tree: ast.Module, roots: set[str]) -> set[str]:
    """Local names that ARE ``asyncio.wait``: ``from asyncio import wait [as w]``, ``w = <alias>.wait``."""
    rebound = {
        node.targets[0].id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and (dotted := dotted_name(node.value)) is not None
        and dotted.rsplit(".", 1)[-1] == "wait"
        and dotted.split(".", 1)[0] in roots
    }
    return from_imports(tree, _ASYNCIO_MODULES, _WAIT_MEMBER) | rebound


def _is_asyncio_wait(func: ast.expr, roots: set[str], wait_names: set[str]) -> bool:
    """Whether ``func`` names ``asyncio.wait``: an attribute on an import alias, or a bound alias."""
    if isinstance(func, ast.Name):
        return func.id in wait_names
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "wait"
        and isinstance(func.value, ast.Name)
        and func.value.id in roots
    )


def _has_deadline(call: ast.Call) -> bool:
    """Whether ``call`` passes a real ``timeout=``: an explicit ``None`` waits forever."""
    return any(
        keyword.arg == "timeout"
        and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is None)
        for keyword in call.keywords
    )


def _unbounded_wait_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Every ``asyncio.wait`` call in ``tree`` with no deadline, spelled through any import alias:
    the call blocks until its condition holds, so a task that never finishes hangs the suite
    rather than failing a named assertion. ``from asyncio import *`` names no alias to bind."""
    roots = module_roots(tree, _ASYNCIO)
    wait_names = _wait_names(tree, roots)
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _has_deadline(node):
            continue
        if not _is_asyncio_wait(node.func, roots, wait_names):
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
    surface=_SUITE_PATHS,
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
        # The module import may carry an alias: the owner name is not the spelling.
        Bites(
            "import asyncio as aio\n\nasync def test_waits(task):\n    await aio.wait({task})\n",
            "asyncio.wait with no timeout",
        ),
        # A dotted submodule import still binds the ROOT name, so ``asyncio.wait`` stays reachable.
        Bites(
            "import asyncio.tasks\n\nasync def test_waits(task):\n    await asyncio.wait({task})\n",
            "asyncio.wait with no timeout",
        ),
        Bites(
            "from asyncio.tasks import wait\n\nasync def test_waits(task):\n    await wait({task})\n",
            "asyncio.wait with no timeout",
        ),
        Bites(
            "from asyncio import wait\n\nasync def test_waits(task):\n    await wait({task})\n",
            "asyncio.wait with no timeout",
        ),
        Bites(
            "from asyncio import wait as w\n\nasync def test_waits(task):\n    await w({task})\n",
            "asyncio.wait with no timeout",
        ),
        # Rebinding the member to a local name hides the callee from the attribute walk.
        Bites(
            "import asyncio\n\nWAIT = asyncio.wait\n\nasync def test_waits(task):\n    await WAIT({task})\n",
            "asyncio.wait with no timeout",
        ),
        # An explicit None is the default: it waits forever, so it is not a deadline.
        Bites(
            "import asyncio\n\nasync def test_waits(task):\n    await asyncio.wait({task}, timeout=None)\n",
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
        Silent(
            "import asyncio as aio\n\n"
            "async def test_waits(runner):\n"
            "    await aio.wait({runner}, timeout=30.0)\n",
            at=_TESTS_ROOT / "api" / "_synthetic_bounded_alias_wait.py",
        ),
        # A lookalike that is not asyncio's wait: the attribute name alone is not the law.
        Silent(
            "import queue\n\ndef test_waits(q):\n    return q.wait()\n",
            at=_TESTS_ROOT / "api" / "_synthetic_other_wait.py",
        ),
        # Nor is a rebound name from another module: the OWNER of the member decides.
        Silent(
            "import queue\n\nWAIT = queue.wait\n\ndef test_waits(q):\n    return WAIT(q)\n",
            at=_TESTS_ROOT / "api" / "_synthetic_other_rebound_wait.py",
        ),
    ),
)

RULES = Registry((SUITE_WAITS_ARE_BOUNDED,))


def test_suite_waits_are_bounded():
    """No test-tree wait on a task is unbounded."""
    RULES.check_all_clean()


def test_suite_waits_are_bounded_rule_has_working_bite() -> None:
    RULES.check_all_bite()
