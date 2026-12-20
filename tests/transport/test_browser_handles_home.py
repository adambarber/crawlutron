"""The handle contracts and launch helpers have one home: their own module.

The driver consumes them; it does not define them (#2064).
"""

from __future__ import annotations

import ast

from crawlutron.transport import browser_driver, browser_handles
from tests._browser_home_helpers import own_definitions, source

_MOVED = ("BrowserHandle", "BrowserContextManager", "launch_key", "browser_closed")


def test_the_moved_names_resolve_to_the_one_home():
    """The driver's names are the handle module's objects, not copies under the old import."""
    for name in _MOVED:
        assert getattr(browser_driver, name) is getattr(browser_handles, name), (
            f"browser_driver.{name} is not browser_handles.{name}: a second home survives the split"
        )


def test_the_driver_body_defines_none_of_the_moved_names():
    """Derived from both modules: the driver must not keep a second home."""
    moved = own_definitions(ast.parse(source(browser_handles)))
    assert set(_MOVED) <= moved, f"the handle module no longer defines {sorted(set(_MOVED) - moved)}"
    still_there = moved & own_definitions(ast.parse(source(browser_driver)))
    assert not still_there, (
        f"the driver still defines {sorted(still_there)}: a definition left beside the "
        "moved helpers is the second home the split exists to delete"
    )
