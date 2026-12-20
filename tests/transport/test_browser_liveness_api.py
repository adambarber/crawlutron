"""Crash detection must probe Playwright's real liveness API.

``Browser`` publishes ``is_connected`` and no ``is_closed``, so a probe of the
invented name read every browser healthy forever; the doubles must match it.
"""

from __future__ import annotations

import ast
from typing import cast

from playwright.async_api import Browser

from crawlutron.transport.browser_driver import BrowserDriver
from crawlutron.transport.render_page import RenderPage
from tests._browser_doubles import BrowserFakeContextManager
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import canonical_tree, class_defs, parsed_source

_BROWSER_DOUBLES = 5
#: Four local copies collapsed behind the shared FakeBrowser in #2308; the pin follows the census.
#: The one suite that must construct an unprobeable browser to prove the guard bites.
_SELF = "tests/transport/test_browser_liveness_api.py"


class _SignallingBrowser:
    """A double publishing exactly the real liveness surface: a method."""

    def __init__(self, connected: bool = True) -> None:
        self.connected = connected

    def is_connected(self) -> bool:
        return self.connected

    async def new_page(self, **kwargs: object) -> RenderPage:
        return cast(RenderPage, object())


class _LivenesslessBrowser:
    """A shape that publishes no liveness signal at all."""

    async def new_page(self, **kwargs: object) -> RenderPage:
        return cast(RenderPage, object())


def _launches(browser: object) -> tuple[BrowserDriver, BrowserFakeContextManager]:
    cm = BrowserFakeContextManager(browser)
    return BrowserDriver(browser_factory=lambda **kwargs: cm), cm


def test_the_real_browser_publishes_is_connected_and_no_is_closed() -> None:
    assert callable(Browser.is_connected), "the real Browser lost the liveness API"
    assert not hasattr(Browser, "is_closed"), "Browser grew is_closed; probe the real name"


async def test_a_connected_browser_is_reused() -> None:
    connected = _SignallingBrowser()
    driver, cm = _launches(connected)
    await driver.open_page(None)
    await driver.open_page(None)
    assert cm.enters == 1, "a connected browser was replaced"


async def test_a_disconnected_browser_is_replaced() -> None:
    connected = _SignallingBrowser()
    driver, cm = _launches(connected)
    await driver.open_page(None)
    connected.connected = False
    await driver.open_page(None)
    assert cm.enters == 2, "a disconnected browser was reused"


async def test_a_shape_with_no_liveness_signal_never_reads_healthy() -> None:
    """No signal must never read as healthy: a dead browser serves errors, not pages."""
    driver, cm = _launches(_LivenesslessBrowser())
    await driver.open_page(None)
    await driver.open_page(None)
    assert cm.enters == 2, "an unprobeable browser was assumed healthy and reused"


def _is_new_page_double(node: ast.ClassDef) -> bool:
    return any(isinstance(item, ast.AsyncFunctionDef) and item.name == "new_page" for item in node.body)


def _doubles_without_liveness(tree: ast.Module) -> list[str]:
    """Browser doubles (they define ``new_page``) missing the real liveness surface."""
    return [
        node.name
        for node in class_defs(tree)
        if any(isinstance(item, ast.AsyncFunctionDef) and item.name == "new_page" for item in node.body)
        and not any(isinstance(item, ast.FunctionDef) and item.name == "is_connected" for item in node.body)
    ]


def test_every_browser_double_publishes_the_real_liveness_api() -> None:
    offenders: list[str] = []
    doubles = 0
    for path in discovered_files(REPO_ROOT / "tests", "*.py"):
        if relative_posix(path) == _SELF:
            continue
        tree = canonical_tree(path)
        doubles += sum(1 for node in class_defs(tree) if _is_new_page_double(node))
        offenders.extend(f"{relative_posix(path)}:{name}" for name in _doubles_without_liveness(tree))
    assert not offenders, "browser doubles publish an invented liveness API:\n" + "\n  ".join(offenders)
    assert doubles >= _BROWSER_DOUBLES, f"the walk found {doubles} browser doubles; it missed the suite"


def test_the_double_walk_bites_on_an_invented_liveness_api() -> None:
    """Failure matrix: a double with only ``is_closed`` must be named, a page double stay quiet."""
    invented = parsed_source(
        "class Fake:\n"
        "    def __init__(self):\n"
        "        self.is_closed = False\n"
        "    async def new_page(self, **kw):\n"
        "        return None\n"
        "class FakePage:\n"
        "    async def close(self):\n"
        "        return None\n",
        filename="<probe>",
    )
    assert _doubles_without_liveness(invented) == ["Fake"]
