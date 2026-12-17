"""Walk-wide monotonic deadline tests for RedirectWalker."""

from __future__ import annotations

from typing import TypeGuard

import pytest

import crawlutron.transport.pinned_dns as pinned_dns
import crawlutron.transport.redirect_walker as _walker_mod
from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport.redirect_walker import RedirectWalker
from tests._clocks import Timeline
from tests._fetcher_factories import ScriptedTransport
from tests._redirect_walker_helpers import (
    ORIGINAL,
    TARGET,
    _CookieStore,
    _redirect,
    _run_walk,
    _terminal,
)


class _AdvancingTransport(ScriptedTransport):
    """Scripted transport that advances the walker's timeline after each hop."""

    def __init__(self, script, timeline: Timeline, advance: float) -> None:
        super().__init__(script)
        self._timeline = timeline
        self._advance = advance

    async def fetch(self, request, *, max_bytes: int) -> HttpFetchResult:
        result = await super().fetch(request, max_bytes=max_bytes)
        self._timeline.advance(self._advance)
        return result


class _CapturingTransport(ScriptedTransport):
    """Captures each hop's timeout_seconds into captured_timeouts."""

    def __init__(self, script, timeline: Timeline, advance: float = 0.0) -> None:
        super().__init__(script)
        self._timeline = timeline
        self._advance = advance
        self.captured_timeouts: list[float] = []

    async def fetch(self, request, *, max_bytes: int):
        self.captured_timeouts.append(request.timeout_seconds)
        result = await super().fetch(request, max_bytes=max_bytes)
        self._timeline.advance(self._advance)
        return result


def _assert_http_408(result: HttpFetchResult | None) -> TypeGuard[HttpFetchResult]:
    assert result is not None
    assert result.status_code == 408, result
    assert result.body == b""
    return True


async def _walk_pinned(
    monkeypatch: pytest.MonkeyPatch,
    transport: _AdvancingTransport | _CapturingTransport,
    *,
    started: float | None = None,
) -> tuple[HttpFetchResult | None, ScriptedTransport, _CookieStore]:
    monkeypatch.setattr(_walker_mod.time, "monotonic", transport._timeline)
    store = _CookieStore()
    walker = RedirectWalker(transport, store_cookies=store)
    result = await walker.walk(ORIGINAL, {}, 10.0, max_bytes=1024, started=started)
    return result, transport, store


async def _walk_started(monkeypatch: pytest.MonkeyPatch) -> _CapturingTransport:
    transport = _CapturingTransport([_terminal()], Timeline(7.0), advance=0.0)
    await _walk_pinned(monkeypatch, transport, started=0.0)
    return transport


async def test_walk_deadline_exhausted_before_first_hop():
    """Deadline exhausted before first hop returns 408."""
    result, _, _ = await _run_walk([_terminal()], timeout_seconds=0.0)
    assert _assert_http_408(result)
    assert result.final_url == ORIGINAL


async def _assert_walk_succeeds_at(script, url) -> None:
    result, _, _ = await _run_walk(script, timeout_seconds=10.0)
    assert result is not None and result.status_code == 200
    assert result.url == url


async def test_walk_deadline_allows_first_hop_when_time_remains():
    """Sufficient time allows first hop to proceed."""
    await _assert_walk_succeeds_at([_terminal(url=ORIGINAL)], ORIGINAL)


async def test_walk_deadline_allows_multi_hop_when_time_remains():
    """Sufficient time allows multiple hops to proceed."""
    await _assert_walk_succeeds_at([_redirect("/y"), _terminal(url=TARGET)], TARGET)


async def test_walk_deadline_boundary_0_1_hop():
    """Boundary: 0 hops vs 1 hop both succeed when time remains."""
    await _assert_walk_succeeds_at([_terminal(url=ORIGINAL)], ORIGINAL)
    await _assert_walk_succeeds_at([_redirect("/y"), _terminal(url=TARGET)], TARGET)


async def test_walk_deadline_exhausted_returns_408_not_hang():
    """Exhausted deadline returns 408, does not hang."""
    result, transport, _ = await _run_walk([_terminal()], timeout_seconds=0.0)
    assert _assert_http_408(result)
    assert len(transport.calls) == 0


@pytest.mark.parametrize("bad_timeout", [-1.0, float("nan"), float("inf")])
async def test_walk_deadline_refuses_bad_timeout(bad_timeout):
    """Non-finite or negative timeout_seconds is refused at the walk door."""
    with pytest.raises(ValueError, match="timeout_seconds"):
        await _run_walk([_terminal()], timeout_seconds=bad_timeout)


async def test_walk_deadline_walks_with_positive_timeout():
    """Positive finite timeout_seconds walks normally."""
    result, _, _ = await _run_walk([_terminal(url=ORIGINAL)], timeout_seconds=5.0)
    assert result is not None and result.status_code == 200
    assert result.url == ORIGINAL


async def test_walk_deadline_hop2_gets_reduced_remainder(monkeypatch):
    """P0-1(a): hop 2's timeout is the reduced remainder (deadline pinned once).

    A per-hop deadline reset mutant is killed by simulating elapsed time.
    """
    transport = _CapturingTransport([_redirect("/y"), _terminal(url=TARGET)], Timeline(0.0), advance=3.0)
    result, _, _ = await _walk_pinned(monkeypatch, transport)
    assert result is not None and result.status_code == 200, result
    assert transport.captured_timeouts == [10.0, 7.0]
    assert transport.captured_timeouts[1] < 10.0


async def _run_advancing(
    monkeypatch, script
) -> tuple[HttpFetchResult | None, ScriptedTransport, _CookieStore]:
    timeline = Timeline(0.0)
    transport = _AdvancingTransport(script, timeline, advance=15.0)
    return await _walk_pinned(monkeypatch, transport)


async def test_walk_deadline_chain_overrun_returns_408(monkeypatch):
    """P0-1(b): redirect chain overrun returns 408, final_url = last fetched URL.

    final_url names ORIGINAL (fetched), never TARGET (undialed).
    """
    result, transport, _ = await _run_advancing(monkeypatch, [_redirect("/y"), _terminal(url=TARGET)])
    assert _assert_http_408(result)
    assert result.final_url == ORIGINAL, result.final_url
    assert len(transport.calls) == 1, transport.calls


async def test_walk_deadline_cookie_not_stored_on_408(monkeypatch):
    """P0-1(c): Set-Cookie not stored when 408 pre-empts the next hop."""
    result, transport, store = await _run_advancing(monkeypatch, [_redirect("/y"), _terminal(url=TARGET)])
    assert _assert_http_408(result)
    assert len(store.calls) == 0, store.calls
    assert len(transport.calls) == 1, transport.calls


async def test_walk_deadline_transport_gets_remaining_budget(monkeypatch):
    """P1-2: first hop gets remaining wall budget (float <= stated).

    Frozen clock leaving ~3s; assertion is strict (< 10.0).
    """
    transport = await _walk_started(monkeypatch)
    assert transport.captured_timeouts == [3.0]
    assert transport.captured_timeouts[0] < 10.0


async def test_walk_never_runs_app_side_dns(monkeypatch):
    """P1-3: the walk performs no app-side resolution; target DNS belongs to the
    proxy. A reintroduced bounded_thread_resolve call sites is named."""
    resolutions: list[object] = []

    async def forbid_resolution(work, *, timeout_seconds: float):
        resolutions.append(work)
        raise AssertionError("app-side DNS inside the redirect walk")

    monkeypatch.setattr(pinned_dns, "bounded_thread_resolve", forbid_resolution)
    transport = await _walk_started(monkeypatch)
    assert resolutions == []
    assert transport.captured_timeouts == [3.0]
