"""Every browser double imports only through ``tests._browser_doubles``: the browser family had four import
homes (#844); the consolidation made one door with one page-fake and one pool-fake implementation behind
it. A from-import off an implementation module is the second altitude the door exists to refuse.
"""

from __future__ import annotations

import ast
import pathlib

from tests._door_imports import (
    TESTS_DIR_PATHS,
    TESTS_PROOF_PATH,
    home_import_offenders,
)
from tests.chokepoint_paths import TESTS_DIR
from tests.chokepoint_walks import tree_paths_under
from tests.rules import Registry, Rule

_BROWSER_DOOR = "tests._browser_doubles"

#: The implementation homes the door re-exports; importing them directly is
#: the drift the consolidation closed.
_IMPLEMENTATION_HOMES = frozenset(
    {
        "tests._browser_page_doubles",
        "tests._browser_pool_doubles",
        "tests._pool_ws_doubles",
    }
)


def _browser_double_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A browser double imported off the door, file and line named."""
    return home_import_offenders(tree, path, homes=_IMPLEMENTATION_HOMES, door=_BROWSER_DOOR)


BROWSER_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR = Rule(
    name="browser-doubles-import-only-through-the-door",
    find=_browser_double_offenders,
    summary=(
        "imports a browser double from an implementation module instead of the "
        "tests._browser_doubles door; one page-fake and one pool-fake live "
        "behind the door, so a direct implementation import is the sprawl #844 "
        "consolidated"
    ),
    scope=lambda *, exclude: tree_paths_under(TESTS_DIR),
    surface=TESTS_DIR_PATHS,
    # The door itself re-exports the implementations; its own body is not a caller.
    skip=frozenset({"tests/_browser_doubles.py"}),
    bite=lambda: (
        "from tests._browser_page_doubles import ScriptedPage\n",
        "from tests._pool_ws_doubles import FakeWS\n",
        "from tests._browser_pool_doubles import SpyRenderer, close_mid_sweep\n",
    ),
    clean=lambda: (
        "from tests._browser_doubles import ScriptedPage, FakeWS, SpyRenderer\n",
        "from tests._browser_doubles import _fake_browser, render_pinned\n",
        # Unrelated helper imports are not this rule's business.
        "from tests._policy_factories import canonical\n",
    ),
    proof_path=TESTS_PROOF_PATH,
)


RULES = Registry((BROWSER_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR,))
test_rules_clean, test_rules_bite = RULES.as_tests()
