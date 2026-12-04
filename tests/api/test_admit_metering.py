"""The robots arm of POST /v1/admit is metered egress: it spends the caller's slot.

The pure arm (check_robots=false) stays off the meter; the metered arm resolves
the same admission seams the crawl doors use and hands the slot back.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from crawlutron.config.settings import CrawlerSettings

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from httpx import AsyncClient

    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
    from crawlutron.storage.caller_key_store import IssuedKey

from tests._app_harnesses import admit_app


@asynccontextmanager
async def _keyed_admit_app(
    tmp_path: Path, *, max_concurrency: int = 1
) -> AsyncGenerator[tuple[AsyncClient, CallerConcurrencyTracker, IssuedKey]]:
    """A keyed admit app: one live key, one sync register, one job store."""
    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
    from crawlutron.storage.caller_key_store import CallerKeyStore
    from tests._async_harnesses import serve
    from tests._policy_factories import job_store as make_store

    app = admit_app(CrawlerSettings.from_mapping({}))
    keys = CallerKeyStore(tmp_path / "keys.db")
    store = make_store(tmp_path / "jobs.db")
    tracker = CallerConcurrencyTracker()
    app.state.caller_key_store = keys
    app.state.job_store = store
    app.state.concurrency_tracker = tracker
    issued = await keys.aissue_key("agent-a", max_concurrency=max_concurrency)
    try:
        async with serve(app) as client:
            yield client, tracker, issued
    finally:
        store.close()
        keys.close()


class TestTheRobotsArmIsMetered:
    """The robots fetch is outbound egress: it spends the caller's admission slot."""

    async def _post_keyed(self, client: AsyncClient, issued: IssuedKey, *, check_robots: bool = True):
        return await client.post(
            "/v1/admit",
            headers={"X-API-Key": issued.secret},
            json={"url": "https://example.com/x", "check_robots": check_robots},
        )

    async def test_a_keyed_caller_over_budget_refuses_before_any_egress(self, tmp_path, monkeypatch):
        """A caller holding its only slot is refused 429 and no robots fetch runs."""
        from crawlutron.service import admit_endpoint

        fetched: list[object] = []

        async def _loader(*args, **kwargs):
            fetched.append(args)
            raise AssertionError("the robots arm fetched past an exhausted admission gate")

        monkeypatch.setattr(admit_endpoint, "load_robots_rules", _loader)
        async with _keyed_admit_app(tmp_path) as (client, tracker, issued):
            await tracker.reserve(issued.key_id, max_concurrency=1)
            response = await self._post_keyed(client, issued)
        assert response.status_code == 429, response.text
        assert response.json()["code"] == "quota_exceeded"
        assert fetched == []

    async def test_a_keyed_caller_under_budget_fetches_and_releases(self, tmp_path, monkeypatch):
        """Under budget the arm fetches once and hands its slot back."""
        from crawlutron.service import admit_endpoint
        from crawlutron.transport.robots import RobotsRules
        from crawlutron.vocabulary.robots import RobotsSource

        fetched: list[object] = []

        async def _loader(target, fetcher, timeout_seconds, *, fetch_and_decode=None, policy=None):
            fetched.append(target)
            return RobotsRules([], [], None, RobotsSource.policy)

        monkeypatch.setattr(admit_endpoint, "load_robots_rules", _loader)
        async with _keyed_admit_app(tmp_path) as (client, tracker, issued):
            response = await self._post_keyed(client, issued)
            in_flight = await tracker.sync_in_flight(issued.key_id)
        assert response.status_code == 200, response.text
        assert response.json()["admitted"] is True
        assert len(fetched) == 1
        assert in_flight == 0, "the metered arm leaked its slot"

    async def test_check_robots_false_spends_nothing(self, tmp_path, monkeypatch):
        """The pure arm stays off the meter: no slot taken, no egress."""
        from crawlutron.service import admit_endpoint

        async def _loader(*args, **kwargs):
            raise AssertionError("the pure arm fired the robots loader")

        monkeypatch.setattr(admit_endpoint, "load_robots_rules", _loader)
        async with _keyed_admit_app(tmp_path) as (client, tracker, issued):
            response = await self._post_keyed(client, issued, check_robots=False)
            in_flight = await tracker.sync_in_flight(issued.key_id)
        assert response.status_code == 200, response.text
        assert response.json()["admitted"] is True
        assert in_flight == 0
