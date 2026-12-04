"""Every loop-guard store double imports only through ``tests._job_store_doubles``:"""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import attribute_reads, from_imports, plain_imports, trees_under
from tests.rules import Bites, Registry, Rule

_STORE_DOUBLES_DOOR = "tests._job_store_doubles"

#: The old second home, deleted by #844; any surviving import is a stale repoint.
_RETIRED_HOME = "tests.api._offload_doubles"

_LOOP_GUARD_NAMES = frozenset(
    {
        "LoopGuardJobStore",
        "LoopGuardResultStore",
        "LoopGuardWatchStore",
        "LoopGuardSharedCookieStore",
        "_off_loop",
        "_refuse_on_loop",
    }
)

_TEST_DIR = REPO_ROOT / "tests"
_TEST_DIR_STORE_PATHS = tuple(path for path, _ in trees_under(_TEST_DIR))


def _plain_import_modules(tree: ast.Module) -> dict[str, str]:
    """Local name -> module for every ``import a.b as c`` reach in the tree."""
    modules: dict[str, str] = {}
    for node in plain_imports(tree):
        for alias in node.names:
            modules[alias.asname or alias.name.split(".", 1)[0]] = alias.name
    return modules


def _store_double_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A loop-guard double reached off the door, by ``from`` import or module handle."""
    out: list[str] = []
    for node in from_imports(tree):
        if node.module != _STORE_DOUBLES_DOOR:
            for alias in node.names:
                if alias.name in _LOOP_GUARD_NAMES and node.module not in (None, _STORE_DOUBLES_DOOR):
                    out.append(
                        f"{relative_posix(path)}:{node.lineno}: {alias.name} must import "
                        f"from {_STORE_DOUBLES_DOOR}, not {node.module}"
                    )
        if node.module == _RETIRED_HOME:
            out.append(
                f"{relative_posix(path)}:{node.lineno}: {_RETIRED_HOME} is retired; "
                f"import the loop-guard doubles from {_STORE_DOUBLES_DOOR}"
            )
    modules = _plain_import_modules(tree)
    for reach in attribute_reads(tree):
        module = modules.get(reach.value.id) if isinstance(reach.value, ast.Name) else None
        if reach.attr not in _LOOP_GUARD_NAMES or module in (None, _STORE_DOUBLES_DOOR, _RETIRED_HOME):
            continue
        out.append(
            f"{relative_posix(path)}:{reach.lineno}: {reach.attr} must import "
            f"from {_STORE_DOUBLES_DOOR}, not {module}"
        )
    for plain in plain_imports(tree):
        if any(alias.name.startswith(_RETIRED_HOME) for alias in plain.names):
            out.append(
                f"{relative_posix(path)}:{plain.lineno}: {_RETIRED_HOME} is retired; "
                f"import the loop-guard doubles from {_STORE_DOUBLES_DOOR}"
            )
    return out


STORE_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR = Rule(
    name="store-doubles-import-only-through-the-door",
    find=_store_double_offenders,
    summary=(
        "imports a loop-guard store double from anywhere but "
        "tests._job_store_doubles; the offload module retired, so a second "
        "home for these doubles is the drift #844 consolidated"
    ),
    scope=lambda *, exclude: trees_under(_TEST_DIR),
    surface=_TEST_DIR_STORE_PATHS,
    bite=lambda: (
        "from tests.api._offload_doubles import LoopGuardJobStore\n",
        "from tests.api._loop_guard import _off_loop\n",
        # A plain-import alias reaches the same double the ``from`` sweep misses (#1880).
        Bites(
            "import tests.api._offload_doubles as d\nx = d.LoopGuardJobStore()\n",
            "is retired",
        ),
        Bites(
            "import tests.api._loop_guard as lg\nx = lg.LoopGuardJobStore()\n",
            "must import",
        ),
    ),
    clean=lambda: (
        "from tests._job_store_doubles import LoopGuardJobStore, _off_loop\n",
        "from tests._job_store_doubles import LoopGuardSharedCookieStore\n",
        # An unrelated name off another helper is not this rule's business.
        "from tests._policy_factories import job_store\n",
        # The door reached through a module handle is the sanctioned import.
        "import tests._job_store_doubles as d\nx = d.LoopGuardJobStore()\n",
    ),
    proof_path=REPO_ROOT / "tests" / "_synthetic.py",
)


RULES = Registry((STORE_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR,))


def test_store_doubles_import_only_through_the_door():
    RULES.check_all_clean()


def test_store_doubles_rule_has_working_bite():
    RULES.check_all_bite()
