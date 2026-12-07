"""The action-verb DSL has one home: its own module, not the driver's body.

The driver executes the table; it does not define it (#2064).
"""

from __future__ import annotations

import ast
import logging
import pathlib
import types

from crawlutron.transport import browser_actions, browser_driver
from crawlutron.transport.browser_actions import ACTION_STEPS
from crawlutron.vocabulary.browser import BROWSER_ACTION_TYPES
from tests._browser_doubles import BrowserFakePage
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

_ROOT = REPO_ROOT.resolve()


def _source(module: types.ModuleType) -> str:
    """The module's source text, read through the tracked-file door."""
    origin = getattr(module, "__file__", None)
    assert isinstance(origin, str), f"{module.__name__} has no source file"
    path = pathlib.Path(origin).resolve()
    contents = discovered_files(_ROOT, path.relative_to(_ROOT).as_posix(), include_content=True)
    assert path in contents, f"{module.__name__} ({path}) is not a tracked file"
    return contents[path]


def _own_definitions(tree: ast.Module) -> set[str]:
    """Every function and class the module's own body defines."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def test_the_verb_handlers_are_defined_in_the_dsl_module():
    """One row per declared action type, and every handler is the new module's."""
    assert set(ACTION_STEPS) == set(BROWSER_ACTION_TYPES)
    rows = set(ACTION_STEPS.values())
    assert len(rows) == len(ACTION_STEPS), "two action types share one row: a copy, not a table"
    record_types = {type(step) for step in rows}
    assert len(record_types) == 1, f"the table mixes record types: {sorted(map(repr, record_types))}"
    record = record_types.pop()
    assert (record.__module__, record.__qualname__) == (browser_actions.__name__, "_ActionStep"), (
        f"the table's rows are {record.__module__}.{record.__qualname__}, not the DSL module's record"
    )
    homes = {step.handler.__module__ for step in rows}
    assert homes == {browser_actions.__name__}, (
        f"the table's handlers live in {sorted(homes)}, not the DSL module: a split that "
        "left the bodies behind is a copy, not a move"
    )


def test_the_driver_re_exports_the_one_table():
    """The old import path still resolves, and to the SAME table, not a copy."""
    assert browser_driver.ACTION_STEPS is ACTION_STEPS


def test_the_driver_body_defines_none_of_the_moved_names():
    """Derived from both modules: the driver must not keep a second home."""
    moved = _own_definitions(ast.parse(_source(browser_actions)))
    assert moved, "the DSL module defines nothing to have moved"
    still_there = moved & _own_definitions(ast.parse(_source(browser_driver)))
    assert not still_there, (
        f"the driver still defines {sorted(still_there)}: a definition left beside the "
        "moved table is the second home the split exists to delete"
    )


def test_the_dsl_module_holds_no_runtime_import_of_the_driver():
    """A runtime edge back into the driver is the cycle ``if TYPE_CHECKING`` avoids."""
    from scripts.module_graph import _imports

    targets = _imports(ast.parse(_source(browser_actions)))
    back_edges = sorted(target for target in targets if target == browser_driver.__name__)
    assert not back_edges, f"the DSL module imports the driver at runtime: {back_edges}"


async def test_a_scroll_at_an_absent_element_is_a_quiet_no_op(caplog):
    """``query_selector`` returning None must not be dereferenced: a None-deref
    would be logged as a failed action, which is the observable this asserts."""
    page = BrowserFakePage()
    with caplog.at_level(logging.WARNING, logger="crawlutron.transport.browser_driver"):
        await browser_driver.BrowserDriver().run_action_chain(page, [{"type": "scroll", "selector": "#gone"}])
    failures = [record.getMessage() for record in caplog.records if getattr(record, "action", "") == "scroll"]
    assert not failures, f"an absent element failed the scroll action: {failures}"
