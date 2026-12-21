"""Deterministic deadline-binding tests for the SDK ``wait_for`` budgets."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync
from crawlutron_sdk.errors import CrawlutronTransportError
from tests._clocks import stalled_loop_clock
from tests.sdk.deadline_harness import DeadlineHarness

_REFUSAL = "crawl abc did not reach a terminal state"


def _async_client(harness: DeadlineHarness, handler) -> CrawlutronClient:
    return CrawlutronClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        timing=harness.timing(),
    )


def _sync_client(harness: DeadlineHarness, handler) -> CrawlutronClientSync:
    return CrawlutronClientSync(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        timing=harness.timing(),
    )


def _sync_retry_refusal(retry_after: str) -> tuple[DeadlineHarness, CrawlutronTransportError]:
    harness = DeadlineHarness()
    with _sync_client_session(harness, harness.throttled_handler(retry_after=retry_after)) as client:
        with pytest.raises(CrawlutronTransportError) as caught:
            client.wait_for("abc", max_wait=1.0, poll_interval=0.01)
    return harness, caught.value


async def _async_retry_refusal(retry_after: str) -> tuple[DeadlineHarness, CrawlutronTransportError]:
    harness = DeadlineHarness()
    async with _async_client_session(harness, harness.throttled_handler(retry_after=retry_after)) as client:
        with pytest.raises(CrawlutronTransportError) as caught:
            await client.wait_for("abc", max_wait=1.0, poll_interval=0.01)
    return harness, caught.value


def _assert_retry_exhausted(harness: DeadlineHarness, error: CrawlutronTransportError) -> None:
    assert _REFUSAL in str(error)
    assert harness.elapsed <= 1.0 + DeadlineHarness.EPSILON
    assert harness.requested_sleeps == [pytest.approx(1.0)]
    assert harness.requested_timeouts == [pytest.approx(1.0)]


def _assert_retry_timeout_recomputed(harness: DeadlineHarness, response) -> None:
    assert response.request_id == "abc"
    assert harness.requested_sleeps == [pytest.approx(0.2)]
    assert harness.requested_timeouts == [pytest.approx(1.0), pytest.approx(0.7)]


def _remaining_time_sequence(harness: DeadlineHarness):
    """The three-poll sequence whose timeouts expose the remaining budget."""
    return harness.sequence_handler([202, 202, 200], cost=0.01)


def _assert_remaining_time_granted(harness: DeadlineHarness, response) -> None:
    assert response.request_id == "abc"
    assert harness.requested_timeouts == [pytest.approx(1.0), pytest.approx(0.99), pytest.approx(0.98)]


def _assert_budget_capped(
    harness: DeadlineHarness, error: CrawlutronTransportError, *, max_wait: float
) -> None:
    assert _REFUSAL in str(error)
    assert harness.elapsed <= max_wait + DeadlineHarness.EPSILON


def _assert_sleep_clamped(harness: DeadlineHarness, *, max_wait: float) -> None:
    assert harness.requested_sleeps == [pytest.approx(max_wait)]
    assert harness.elapsed <= max_wait + DeadlineHarness.EPSILON


def _sync_wait_error(harness: DeadlineHarness, **kwargs) -> CrawlutronTransportError:
    with _sync_client_session(harness, harness.poll_handler()) as client:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            client.wait_for("abc", **kwargs)
    return excinfo.value


def _sync_response(harness: DeadlineHarness, handler, **kwargs):
    with _sync_client_session(harness, handler) as client:
        return client.wait_for("abc", **kwargs)


async def _async_wait_error(harness: DeadlineHarness, **kwargs) -> CrawlutronTransportError:
    async with _async_client_session(harness, harness.poll_handler()) as client:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            await client.wait_for("abc", **kwargs)
    return excinfo.value


async def _async_response(harness: DeadlineHarness, handler, **kwargs):
    async with _async_client_session(harness, handler) as client:
        return await client.wait_for("abc", **kwargs)


@contextmanager
def _sync_client_session(harness: DeadlineHarness, handler):
    client = _sync_client(harness, handler)
    try:
        yield client
    finally:
        client.close()


@asynccontextmanager
async def _async_client_session(harness: DeadlineHarness, handler):
    client = _async_client(harness, handler)
    try:
        yield client
    finally:
        await client.aclose()


class TestSyncDeadlineBinding:
    """The sync client's budget is a deadline, not a loop guard."""

    def test_fetch_longer_than_budget_is_capped(self):
        """A fetch that would overrun the budget is bounded by the remaining time."""
        harness = DeadlineHarness()
        with _sync_client_session(harness, harness.poll_handler(cost=0.15)) as client:
            with pytest.raises(CrawlutronTransportError) as excinfo:
                client.wait_for("abc", max_wait=0.02, poll_interval=0.01)
        _assert_budget_capped(harness, excinfo.value, max_wait=0.02)

    def test_sleep_longer_than_budget_is_capped(self):
        """A poll interval longer than the budget is clamped, not slept in full."""
        harness = DeadlineHarness()
        with _sync_client_session(harness, harness.poll_handler()) as client:
            with pytest.raises(CrawlutronTransportError):
                client.wait_for("abc", max_wait=0.05, poll_interval=10.0)
        _assert_sleep_clamped(harness, max_wait=0.05)

    def test_expired_budget_refuses_without_polling(self):
        """A non-positive budget refuses before the first fetch."""
        harness = DeadlineHarness()
        error = _sync_wait_error(harness, max_wait=0.0)

        assert _REFUSAL in str(error)
        assert harness.requested_timeouts == []
        assert harness.elapsed == 0

    def test_budget_boundary_stops_at_the_deadline(self):
        """A fetch that exactly consumes the budget leaves no poll: it refuses."""
        harness = DeadlineHarness()
        with _sync_client_session(harness, harness.poll_handler(cost=0.02)) as client:
            with pytest.raises(CrawlutronTransportError):
                client.wait_for("abc", max_wait=0.02, poll_interval=0.0)

        assert harness.elapsed == pytest.approx(0.02)

    def test_every_fetch_is_granted_the_remaining_time(self):
        """Each poll hands the transport the budget still unspent."""
        harness = DeadlineHarness()
        response = _sync_response(harness, _remaining_time_sequence(harness), max_wait=1.0, poll_interval=0.0)
        _assert_remaining_time_granted(harness, response)

    def test_no_budget_polls_until_success(self):
        """``max_wait=None`` still reaches a terminal response."""
        harness = DeadlineHarness()
        response = _sync_response(
            harness, harness.sequence_handler([202, 202, 200]), max_wait=None, poll_interval=0.0
        )

        assert response.request_id == "abc"
        assert harness.requested_timeouts == [300.0, 300.0, 300.0]

    def test_budget_does_not_leak_across_calls(self):
        """Each call binds its own deadline: a spent budget cannot poison the next."""
        harness = DeadlineHarness()
        with _sync_client_session(harness, harness.sequence_handler([200])) as client:
            with pytest.raises(CrawlutronTransportError):
                client.wait_for("abc", max_wait=0.0)
            response = client.wait_for("abc", max_wait=1.0, poll_interval=0.0)

        assert response.request_id == "abc"

    def test_expiry_refusal_is_not_a_raw_timeout(self):
        """The expiry surfaces as the documented refusal, never ``TimeoutError``."""
        harness = DeadlineHarness()
        error = _sync_wait_error(harness, max_wait=0.01, poll_interval=0.004)

        assert not isinstance(error, TimeoutError)
        assert "within 0.01s" in str(error)

    def test_sync_retry_after_beyond_budget_is_clamped_and_not_resent(self):
        """Mutant: unclamped retry sleep overshoots; a missing guard resends after expiry."""
        harness, error = _sync_retry_refusal("30")
        _assert_retry_exhausted(harness, error)

    def test_sync_in_budget_retry_recomputes_the_per_attempt_timeout(self):
        """Mutant: stale remaining grants the resend the original timeout."""
        harness = DeadlineHarness()
        with _sync_client_session(harness, harness.throttled_handler(retry_after="0.2", cost=0.1)) as client:
            response = client.wait_for("abc", max_wait=1.0, poll_interval=0.0)
        _assert_retry_timeout_recomputed(harness, response)


class TestAsyncDeadlineBinding:
    """The async client's budget is a deadline, not a loop guard."""

    @pytest.mark.asyncio
    async def test_fetch_longer_than_budget_is_capped(self):
        """A fetch that would overrun the budget is bounded by the remaining time."""
        harness = DeadlineHarness()
        async with _async_client_session(harness, harness.poll_handler(cost=0.15)) as client:
            with pytest.raises(CrawlutronTransportError) as excinfo:
                await client.wait_for("abc", max_wait=0.02, poll_interval=0.01)
        _assert_budget_capped(harness, excinfo.value, max_wait=0.02)

    @pytest.mark.asyncio
    async def test_sleep_longer_than_budget_is_capped(self):
        """A poll interval longer than the budget is clamped, not slept in full."""
        harness = DeadlineHarness()
        await _async_wait_error(harness, max_wait=0.05, poll_interval=10.0)
        _assert_sleep_clamped(harness, max_wait=0.05)

    @pytest.mark.asyncio
    async def test_expired_budget_refuses_without_polling(self):
        """A non-positive budget refuses before the first fetch."""
        harness = DeadlineHarness()
        await _async_wait_error(harness, max_wait=0.0)

        assert harness.requested_timeouts == []

    @pytest.mark.asyncio
    async def test_budget_boundary_stops_at_the_deadline(self):
        """A fetch that exactly consumes the budget leaves no poll: it refuses."""
        harness = DeadlineHarness()
        async with _async_client_session(harness, harness.poll_handler(cost=0.02)) as client:
            with pytest.raises(CrawlutronTransportError):
                await client.wait_for("abc", max_wait=0.02, poll_interval=0.0)

        assert harness.elapsed == pytest.approx(0.02)

    @pytest.mark.asyncio
    async def test_every_fetch_is_granted_the_remaining_time(self):
        """Each poll hands the transport the budget still unspent."""
        harness = DeadlineHarness()
        response = await _async_response(
            harness, _remaining_time_sequence(harness), max_wait=1.0, poll_interval=0.0
        )
        _assert_remaining_time_granted(harness, response)

    @pytest.mark.asyncio
    async def test_no_budget_polls_until_success(self):
        """``max_wait=None`` still reaches a terminal response."""
        harness = DeadlineHarness()
        async with _async_client_session(harness, harness.sequence_handler([202, 200])) as client:
            response = await client.wait_for("abc", max_wait=None, poll_interval=0.0)

        assert response.request_id == "abc"
        assert harness.requested_timeouts == [300.0, 300.0]

    @pytest.mark.asyncio
    async def test_expiry_refusal_is_not_a_raw_timeout(self):
        """The expiry surfaces as the documented refusal, never ``TimeoutError``."""
        harness = DeadlineHarness()
        error = await _async_wait_error(harness, max_wait=0.01, poll_interval=0.004)

        assert not isinstance(error, TimeoutError)
        assert "within 0.01s" in str(error)

    @pytest.mark.asyncio
    async def test_async_poll_timer_expiry_maps_to_timeout_refusal(self, monkeypatch):
        """Kills a raw TimeoutError escaping the async poll timer or chaining a cause."""
        stalled_loop_clock(monkeypatch, jump=50.0, arm_below=26.0)
        harness = DeadlineHarness()

        async def handler(request: httpx.Request) -> httpx.Response:
            harness._record_request(request, cost=0.0)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            return httpx.Response(
                202,
                json={"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"},
            )

        client = _async_client(harness, handler)
        try:
            with pytest.raises(CrawlutronTransportError) as caught:
                await client.wait_for("abc", max_wait=1.0, poll_interval=0.1)
        finally:
            await client.aclose()
        assert type(caught.value) is CrawlutronTransportError
        assert str(caught.value) == "crawl abc did not reach a terminal state within 1.0s"
        assert caught.value.__cause__ is None
        assert harness.requested_sleeps == []
        assert harness.requested_timeouts == [pytest.approx(1.0)]

    @pytest.mark.asyncio
    async def test_async_retry_after_beyond_budget_is_clamped_and_not_resent(self):
        """Mutant: unclamped retry sleep overshoots; a missing guard resends after expiry."""
        harness, error = await _async_retry_refusal("30")
        _assert_retry_exhausted(harness, error)

    @pytest.mark.asyncio
    async def test_async_in_budget_retry_recomputes_the_per_attempt_timeout(self):
        """Mutant: stale remaining grants the resend the original timeout."""
        harness = DeadlineHarness()
        async with _async_client_session(
            harness, harness.throttled_handler(retry_after="0.2", cost=0.1)
        ) as client:
            response = await client.wait_for("abc", max_wait=1.0, poll_interval=0.0)
        _assert_retry_timeout_recomputed(harness, response)
