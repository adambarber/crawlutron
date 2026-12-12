"""The cffi stream read honors the caller's total deadline (#1113).

The per-chunk backstop alone let a pending ``queue.get`` outlive the walker
deadline; the read now opens ``asyncio.timeout`` over the remaining budget.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import crawlutron.transport.cffi_transport as cffi_transport
from crawlutron.transport.cffi_transport import CffiTransport
from crawlutron.transport.transport import FetchRequest
from tests._cffi_doubles import CffiResponseDouble, RecordingSession
from tests._clocks import Timeline
from tests._policy_factories import canonical

URL = "http://example.test/page"
_BUDGET_SECONDS = 0.05
_DIAL_SECONDS = 0.02


class _TimeoutBudgetSpy:
    """Records every end-to-end deadline the read opens, then behaves exactly
    like ``asyncio.timeout``: the budget handed to the wrapper is the observable."""

    def __init__(self) -> None:
        self.budgets: list[float | None] = []
        # Captured before the patch lands: the module patch is global to asyncio.
        self._real = asyncio.timeout

    def timeout(self, delay: float | None) -> asyncio.Timeout:
        self.budgets.append(delay)
        return self._real(delay)


class _DialLagSession(RecordingSession):
    """A session whose dial spends part of the caller's budget on the clock."""

    def __init__(self, timeline: Timeline) -> None:
        super().__init__()
        self._timeline = timeline

    async def get(self, url, **kwargs):
        self._timeline.advance(_DIAL_SECONDS)
        return await super().get(url, **kwargs)


def _stalled_session(stub_builder, session: RecordingSession | None = None) -> RecordingSession:
    """Install a session whose one response yields a chunk and then wedges."""
    session = session or RecordingSession()
    session.response = CffiResponseDouble([b"first"])
    stub_builder("cffi", lambda settings: session)
    return session


async def test_a_stalled_chunk_read_ends_at_the_caller_deadline(stub_builder, monkeypatch):
    """The pending ``queue.get`` is bounded by the caller's deadline, not only
    between chunks: without it a stalled producer waits out the 10s backstop."""
    spy = _TimeoutBudgetSpy()
    monkeypatch.setattr(cffi_transport.asyncio, "timeout", spy.timeout)
    _stalled_session(stub_builder)
    request = FetchRequest(headers={}, url=canonical(URL), timeout_seconds=_BUDGET_SECONDS)

    with pytest.raises(TimeoutError):
        await CffiTransport().fetch(request, max_bytes=4096)

    assert spy.budgets, "the cffi chunk read opened no total deadline"
    assert all(budget is not None and 0 < budget <= _BUDGET_SECONDS for budget in spy.budgets), spy.budgets


async def test_the_total_deadline_is_the_remaining_budget(stub_builder, monkeypatch):
    """The bound is the caller's deadline MINUS what the hop already spent,
    exactly the httpx sibling's arithmetic; the full budget would be too loose."""
    spy = _TimeoutBudgetSpy()
    monkeypatch.setattr(cffi_transport.asyncio, "timeout", spy.timeout)
    timeline = Timeline()
    monkeypatch.setattr(cffi_transport, "time", SimpleNamespace(monotonic=timeline))
    _stalled_session(stub_builder, _DialLagSession(timeline))
    request = FetchRequest(headers={}, url=canonical(URL), timeout_seconds=_BUDGET_SECONDS)

    with pytest.raises(TimeoutError):
        await CffiTransport().fetch(request, max_bytes=4096)

    assert spy.budgets and spy.budgets[0] is not None
    assert spy.budgets[0] == pytest.approx(_BUDGET_SECONDS - _DIAL_SECONDS), (
        "the read budget did not charge the dial's consumption"
    )
