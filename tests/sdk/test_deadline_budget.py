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
        client = _sync_client(harness, harness.poll_handler())
        try:
            with pytest.raises(CrawlutronTransportError) as excinfo:
                client.wait_for("abc", max_wait=0.0)
        finally:
            client.close()

        assert _REFUSAL in str(excinfo.value)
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
        client = _sync_client(harness, harness.sequence_handler([202, 202, 200], cost=0.01))
        try:
            response = client.wait_for("abc", max_wait=1.0, poll_interval=0.0)
        finally:
            client.close()

        assert response.request_id == "abc"
        assert harness.requested_timeouts == [
            pytest.approx(1.0),
            pytest.approx(0.99),
            pytest.approx(0.98),
        ]

    def test_no_budget_polls_until_success(self):
        """``max_wait=None`` still reaches a terminal response."""
        harness = DeadlineHarness()
        client = _sync_client(harness, harness.sequence_handler([202, 202, 200]))
        try:
            response = client.wait_for("abc", max_wait=None, poll_interval=0.0)
        finally:
            client.close()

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
        client = _sync_client(harness, harness.poll_handler())
        try:
            with pytest.raises(CrawlutronTransportError) as excinfo:
                client.wait_for("abc", max_wait=0.01, poll_interval=0.004)
        finally:
            client.close()

        assert not isinstance(excinfo.value, TimeoutError)
        assert "within 0.01s" in str(excinfo.value)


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
        client = _async_client(harness, harness.poll_handler())
        try:
            with pytest.raises(CrawlutronTransportError):
                await client.wait_for("abc", max_wait=0.05, poll_interval=10.0)
        finally:
            await client.aclose()

        assert harness.requested_sleeps == [pytest.approx(0.05)]
        assert harness.elapsed <= 0.05 + DeadlineHarness.EPSILON

    @pytest.mark.asyncio
    async def test_expired_budget_refuses_without_polling(self):
        """A non-positive budget refuses before the first fetch."""
        harness = DeadlineHarness()
        client = _async_client(harness, harness.poll_handler())
        try:
            with pytest.raises(CrawlutronTransportError):
                await client.wait_for("abc", max_wait=0.0)
        finally:
            await client.aclose()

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
        client = _async_client(harness, harness.sequence_handler([202, 202, 200], cost=0.01))
        try:
            response = await client.wait_for("abc", max_wait=1.0, poll_interval=0.0)
        finally:
            await client.aclose()

        assert response.request_id == "abc"
        assert harness.requested_timeouts == [
            pytest.approx(1.0),
            pytest.approx(0.99),
            pytest.approx(0.98),
        ]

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
        client = _async_client(harness, harness.poll_handler())
        try:
            with pytest.raises(CrawlutronTransportError) as excinfo:
                await client.wait_for("abc", max_wait=0.01, poll_interval=0.004)
        finally:
            await client.aclose()

        assert not isinstance(excinfo.value, TimeoutError)
        assert "within 0.01s" in str(excinfo.value)
