"""Deterministic deadline-binding tests for the SDK ``wait_for`` budgets."""

from __future__ import annotations

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync
from crawlutron_sdk.errors import CrawlutronTransportError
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


def _sync_throttled(retry_after: str, *, cost: float = 0.0) -> tuple[DeadlineHarness, CrawlutronClientSync]:
    harness = DeadlineHarness()
    return harness, _sync_client(harness, harness.throttled_handler(retry_after=retry_after, cost=cost))


def _async_throttled(retry_after: str, *, cost: float = 0.0) -> tuple[DeadlineHarness, CrawlutronClient]:
    harness = DeadlineHarness()
    return harness, _async_client(harness, harness.throttled_handler(retry_after=retry_after, cost=cost))


def _sync_retry_refusal(retry_after: str) -> tuple[DeadlineHarness, CrawlutronTransportError]:
    harness, client = _sync_throttled(retry_after)
    try:
        with pytest.raises(CrawlutronTransportError) as caught:
            client.wait_for("abc", max_wait=1.0, poll_interval=0.01)
    finally:
        client.close()
    return harness, caught.value


async def _async_retry_refusal(retry_after: str) -> tuple[DeadlineHarness, CrawlutronTransportError]:
    harness, client = _async_throttled(retry_after)
    try:
        with pytest.raises(CrawlutronTransportError) as caught:
            await client.wait_for("abc", max_wait=1.0, poll_interval=0.01)
    finally:
        await client.aclose()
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


def _expected_timeouts() -> list[object]:
    return [pytest.approx(1.0), pytest.approx(0.99), pytest.approx(0.98)]


def _remaining_time_sequence(harness: DeadlineHarness):
    """The three-poll sequence whose timeouts expose the remaining budget."""
    return harness.sequence_handler([202, 202, 200], cost=0.01)


def _assert_remaining_time_granted(harness: DeadlineHarness, response) -> None:
    assert response.request_id == "abc"
    assert harness.requested_timeouts == _expected_timeouts()


def _sync_wait_error(harness: DeadlineHarness, **kwargs) -> CrawlutronTransportError:
    client = _sync_client(harness, harness.poll_handler())
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            client.wait_for("abc", **kwargs)
    finally:
        client.close()
    return excinfo.value


def _sync_response(harness: DeadlineHarness, handler, **kwargs):
    client = _sync_client(harness, handler)
    try:
        return client.wait_for("abc", **kwargs)
    finally:
        client.close()


async def _async_wait_error(harness: DeadlineHarness, **kwargs) -> CrawlutronTransportError:
    client = _async_client(harness, harness.poll_handler())
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            await client.wait_for("abc", **kwargs)
    finally:
        await client.aclose()
    return excinfo.value


async def _async_response(harness: DeadlineHarness, handler, **kwargs):
    client = _async_client(harness, handler)
    try:
        return await client.wait_for("abc", **kwargs)
    finally:
        await client.aclose()


class TestSyncDeadlineBinding:
    """The sync client's budget is a deadline, not a loop guard."""

    def test_fetch_longer_than_budget_is_capped(self):
        """A fetch that would overrun the budget is bounded by the remaining time."""
        harness = DeadlineHarness()
        client = _sync_client(harness, harness.poll_handler(cost=0.15))
        try:
            with pytest.raises(CrawlutronTransportError) as excinfo:
                client.wait_for("abc", max_wait=0.02, poll_interval=0.01)
        finally:
            client.close()

        assert _REFUSAL in str(excinfo.value)
        assert harness.elapsed <= 0.02 + DeadlineHarness.EPSILON

    def test_sleep_longer_than_budget_is_capped(self):
        """A poll interval longer than the budget is clamped, not slept in full."""
        harness = DeadlineHarness()
        client = _sync_client(harness, harness.poll_handler())
        try:
            with pytest.raises(CrawlutronTransportError):
                client.wait_for("abc", max_wait=0.05, poll_interval=10.0)
        finally:
            client.close()

        assert harness.requested_sleeps == [pytest.approx(0.05)]
        assert harness.elapsed <= 0.05 + DeadlineHarness.EPSILON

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
        client = _sync_client(harness, harness.poll_handler(cost=0.02))
        try:
            with pytest.raises(CrawlutronTransportError):
                client.wait_for("abc", max_wait=0.02, poll_interval=0.0)
        finally:
            client.close()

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
        client = _sync_client(harness, harness.sequence_handler([200]))
        try:
            with pytest.raises(CrawlutronTransportError):
                client.wait_for("abc", max_wait=0.0)
            response = client.wait_for("abc", max_wait=1.0, poll_interval=0.0)
        finally:
            client.close()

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
        harness, client = _sync_throttled("0.2", cost=0.1)
        try:
            response = client.wait_for("abc", max_wait=1.0, poll_interval=0.0)
        finally:
            client.close()
        _assert_retry_timeout_recomputed(harness, response)


class TestAsyncDeadlineBinding:
    """The async client's budget is a deadline, not a loop guard."""

    @pytest.mark.asyncio
    async def test_fetch_longer_than_budget_is_capped(self):
        """A fetch that would overrun the budget is bounded by the remaining time."""
        harness = DeadlineHarness()
        client = _async_client(harness, harness.poll_handler(cost=0.15))
        try:
            with pytest.raises(CrawlutronTransportError) as excinfo:
                await client.wait_for("abc", max_wait=0.02, poll_interval=0.01)
        finally:
            await client.aclose()

        assert _REFUSAL in str(excinfo.value)
        assert harness.elapsed <= 0.02 + DeadlineHarness.EPSILON

    @pytest.mark.asyncio
    async def test_sleep_longer_than_budget_is_capped(self):
        """A poll interval longer than the budget is clamped, not slept in full."""
        harness = DeadlineHarness()
        await _async_wait_error(harness, max_wait=0.05, poll_interval=10.0)

        assert harness.requested_sleeps == [pytest.approx(0.05)]
        assert harness.elapsed <= 0.05 + DeadlineHarness.EPSILON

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
        client = _async_client(harness, harness.poll_handler(cost=0.02))
        try:
            with pytest.raises(CrawlutronTransportError):
                await client.wait_for("abc", max_wait=0.02, poll_interval=0.0)
        finally:
            await client.aclose()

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
        client = _async_client(harness, harness.sequence_handler([202, 200]))
        try:
            response = await client.wait_for("abc", max_wait=None, poll_interval=0.0)
        finally:
            await client.aclose()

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
    async def test_async_retry_after_beyond_budget_is_clamped_and_not_resent(self):
        """Mutant: unclamped retry sleep overshoots; a missing guard resends after expiry."""
        harness, error = await _async_retry_refusal("30")
        _assert_retry_exhausted(harness, error)

    @pytest.mark.asyncio
    async def test_async_in_budget_retry_recomputes_the_per_attempt_timeout(self):
        """Mutant: stale remaining grants the resend the original timeout."""
        harness, client = _async_throttled("0.2", cost=0.1)
        try:
            response = await client.wait_for("abc", max_wait=1.0, poll_interval=0.0)
        finally:
            await client.aclose()
        _assert_retry_timeout_recomputed(harness, response)
