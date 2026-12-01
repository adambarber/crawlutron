"""The evaluate ceiling reads through an injectable seam so tests can
bound a wedged render in 0.1s instead of waiting out the real 5s ceiling;
production keeps the 5.0 default.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.transport import timeouts
from tests._browser_doubles import BrowserFakePage

_HANG_GUARD_SECONDS = 8.0


def _never_returns():
    """The awaitable shape every ceiling test cancels."""

    async def op():
        await asyncio.Event().wait()
        raise AssertionError("unreachable: the ceiling must cancel this read")

    return op()


async def _captured_ceiling(monkeypatch, read) -> float | None:
    """Run ``read`` and return the timeout its ``asyncio.wait_for`` was given.

    The ceiling is the observable: the read itself is what decides the bound, so
    asserting the passed timeout is exact and needs no elapsed time at all.
    """
    seen: list[float | None] = []
    real_wait_for = asyncio.wait_for

    async def spy(awaitable, timeout=None):
        seen.append(timeout)
        return await real_wait_for(awaitable, timeout=timeout)

    monkeypatch.setattr(timeouts.asyncio, "wait_for", spy)
    with pytest.raises(TimeoutError):
        await real_wait_for(read(), timeout=_HANG_GUARD_SECONDS)
    assert len(seen) == 1, f"the read was bounded {len(seen)} times, not once: {seen}"
    return seen[0]


class _NeverReturningPage(BrowserFakePage):
    """A page whose evaluate never returns: the shape the ceiling must cancel."""

    async def evaluate(self, expression, *a, **k):
        await _never_returns()


async def test_ceiling_injection_cancels_a_wedged_evaluate(monkeypatch):
    """A 0.1s injected ceiling is the bound a wedged evaluate is HANDED, and it
    cancels the read -- the seam the wedge suites ride instead of the real 5s."""
    monkeypatch.setattr(timeouts, "EVALUATE_CEILING_SECONDS_OVERRIDE", 0.1)

    def read():
        return timeouts.bounded_evaluate(_NeverReturningPage(), "() => document.title")

    bounded = await _captured_ceiling(monkeypatch, read)
    assert bounded == 0.1, f"bounded_evaluate ignored the injected ceiling: {bounded}"


async def test_ceiling_injection_cancels_a_wedged_content_read(monkeypatch):
    """bounded_content rides the same seam: a wedged page.content() is handed the
    injected 0.1s ceiling, which cancels it instead of the real 5s."""

    class _WedgedContentPage(BrowserFakePage):
        async def content(self):
            await asyncio.Event().wait()
            raise AssertionError("unreachable: the ceiling must cancel this read")

    monkeypatch.setattr(timeouts, "EVALUATE_CEILING_SECONDS_OVERRIDE", 0.1)

    def read():
        return timeouts.bounded_content(_WedgedContentPage())

    bounded = await _captured_ceiling(monkeypatch, read)
    assert bounded == 0.1, f"bounded_content ignored the injected ceiling: {bounded}"


def test_production_ceiling_is_unchanged_and_seam_defaults_off():
    """The production constant stays 5.0 and the seam defaults to unset, so
    the override is a test-only knob, never a silently lowered posture."""
    assert timeouts.MAX_EVALUATE_TIMEOUT_SECONDS == 5.0
    assert timeouts.EVALUATE_CEILING_SECONDS_OVERRIDE is None


async def test_without_injection_the_constant_bounds_the_read(monkeypatch):
    """With the seam unset, bounded_read reads MAX_EVALUATE_TIMEOUT_SECONDS
    itself (pinned to 0.1 here so the read still ends promptly; the production
    value is pinned separately)."""
    monkeypatch.setattr(timeouts, "MAX_EVALUATE_TIMEOUT_SECONDS", 0.1)
    bounded = await _captured_ceiling(monkeypatch, lambda: timeouts.bounded_read(_never_returns()))
    assert bounded == 0.1, f"bounded_read ignored the ceiling constant: {bounded}"


async def test_the_override_wins_over_the_production_constant(monkeypatch):
    """The seam's whole point: when set, the override IS the bound the read gets."""
    monkeypatch.setattr(timeouts, "MAX_EVALUATE_TIMEOUT_SECONDS", 5.0)
    monkeypatch.setattr(timeouts, "EVALUATE_CEILING_SECONDS_OVERRIDE", 0.25)
    bounded = await _captured_ceiling(monkeypatch, lambda: timeouts.bounded_read(_never_returns()))
    assert bounded == 0.25, f"the override did not decide the bound: {bounded}"
