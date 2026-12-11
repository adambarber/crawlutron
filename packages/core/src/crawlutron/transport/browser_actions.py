"""The action-verb DSL: the one table a policy action dispatches through."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, NamedTuple

from crawlutron.transport.driver_config import ACTION_WAIT_MS, bounded_seconds
from crawlutron.vocabulary.browser import ACTIONS_REQUIRING_SELECTOR, BrowserAction
from crawlutron.vocabulary.limits import MAX_ACTION_WAIT_SECONDS

if TYPE_CHECKING:
    from crawlutron.transport.browser_driver import BrowserDriver
    from crawlutron.transport.render_page import RenderPage


async def _click_verb(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    await page.click(str(action.get("selector", "")))


async def _fill_verb(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    await page.fill(str(action.get("selector", "")), str(action.get("value", "")))


async def _hover_verb(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    await page.hover(str(action.get("selector", "")))


async def _scroll_verb(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    element = await page.query_selector(str(action.get("selector", "")))
    if element is not None:
        await element.scroll_into_view_if_needed()


async def _scroll_bottom_verb(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")


async def _wait_verb(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    await page.wait_for_selector(str(action.get("selector", "")), timeout=ACTION_WAIT_MS(action))


async def _wait_seconds_verb(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    await driver.sleep_between_steps(bounded_seconds(action.get("seconds", 1), MAX_ACTION_WAIT_SECONDS))


async def _refuse_execute_js(driver: BrowserDriver, page: RenderPage, action: BrowserAction) -> None:
    """Refuse arbitrary JS execution (RCE-class risk)."""
    return None


class _ActionStep(NamedTuple):
    handler: Callable[[BrowserDriver, RenderPage, BrowserAction], Awaitable[None]]
    needs_selector: bool


#: The bounded vocabulary the chain executes. ``needs_selector`` derives from
#: the shared vocabulary so the table and the model refusal cannot drift.
ACTION_STEPS: dict[str, _ActionStep] = {
    name: _ActionStep(handler, name in ACTIONS_REQUIRING_SELECTOR)
    for name, handler in (
        ("click", _click_verb),
        ("fill", _fill_verb),
        ("hover", _hover_verb),
        ("scroll", _scroll_verb),
        ("scroll_bottom", _scroll_bottom_verb),
        ("wait", _wait_verb),
        ("wait_seconds", _wait_seconds_verb),
        ("execute_js", _refuse_execute_js),
    )
}
