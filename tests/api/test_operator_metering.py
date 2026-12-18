"""The operator gate meters its negative guesses: /v1/keys and /metrics pace wrong-token guesses through the
shared admin bucket -- 5 misses, then a 60s cooldown refusing 429 before any comparison work.
policy-suggestions meters wrong-token guesses per-credential only.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from crawlutron.runtime.metrics import get_metrics, unbind_metric_counters
from crawlutron.storage.caller_key_store import CallerKeyStore
from crawlutron.storage.coordination_counters import CoordinationCounters
from crawlutron_rest.api.keys_router import router as keys_router
from crawlutron_rest.api.metrics_router import router as metrics_router
from crawlutron_rest.api.throttle import Throttle, shared_throttle
from tests._app_factory import serve_fresh_app
from tests._app_harnesses import harness_app
from tests._quota_harness import TEST_ADMIN_TOKEN, keyed_overrides


@pytest.fixture(autouse=True)
def _unbind_metric_counters():
    """Detach the singleton metrics store after a test bound it to scratch counters."""
    yield
    unbind_metric_counters()


async def test_metrics_wrong_token_guesses_trip_the_cooldown():
    """MAX_FAILURES wrong tokens on /metrics pace the admin bucket; the next
    operator-gated guess is a 429 before comparison work (parity with /v1/keys)."""
    async with serve_fresh_app() as (_, client):
        for i in range(Throttle.MAX_FAILURES):
            response = await client.get("/metrics", headers={"X-API-Key": f"wrong-{i}"})
            assert response.status_code == 200, response.text
        throttled = await client.get("/metrics", headers={"X-API-Key": "wrong-999"})
        assert throttled.status_code == 429, throttled.text
        assert throttled.json()["code"] == "key_verify_throttled"


async def test_metrics_exhausted_bucket_still_serves_base_exposition():
    """The cooldown paces operator DETAIL, not the base scrape: an anonymous
    /metrics stays 200 with base families only."""
    throttle = shared_throttle()
    for _ in range(Throttle.MAX_FAILURES):
        await throttle.arecord_admin_failure()
    async with serve_fresh_app() as (_, client):
        response = await client.get("/metrics")
        assert response.status_code == 200, response.text
        assert "by_caller_total" not in response.text


@contextlib.asynccontextmanager
async def _same_ip_metrics_keys(tmp_path: Path) -> AsyncGenerator[tuple[AsyncClient, CallerKeyStore]]:
    """A keys+metrics app served from ONE fixed remote address, with one scrapeable metric."""
    await get_metrics().bind_counters(CoordinationCounters(tmp_path / "counters.db"))
    await get_metrics().observe_crawl(caller_id="key_a")
    keys = CallerKeyStore(tmp_path / "keys.db")
    app = harness_app(keys_router, metrics_router)
    for dependency, factory in keyed_overrides(app, keys).items():
        app.dependency_overrides[dependency] = factory
    transport = ASGITransport(app=app, client=("198.51.100.8", 40010))
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, keys
    finally:
        tracker = getattr(app.state, "concurrency_tracker", None)
        if tracker is not None:
            tracker.close()
        keys.close()


async def test_a_live_caller_key_never_arms_the_shared_admin_ladder(tmp_path):
    """Mutant killed: recording every non-operator secret as an admin failure."""
    async with _same_ip_metrics_keys(tmp_path) as (client, keys):
        issued = await keys.aissue_key("agent-a")
        for _ in range(Throttle.MAX_FAILURES):
            response = await client.get("/metrics", headers={"X-API-Key": issued.secret})
            assert response.status_code == 200, response.text
            assert "by_caller_total" not in response.text
        detail = await client.get("/metrics", headers={"X-API-Key": TEST_ADMIN_TOKEN})
        assert detail.status_code == 200, detail.text
        assert 'crawler_crawl_requests_by_caller_total{caller="key_a"}' in detail.text
        minted = await client.post(
            "/v1/keys", json={"label": "operator-a"}, headers={"X-API-Key": TEST_ADMIN_TOKEN}
        )
        assert minted.status_code == 201, minted.text


async def test_a_wrong_body_for_a_live_key_id_still_arms_the_shared_admin_ladder(tmp_path):
    """Mutant killed: treating any caller-key-shaped presenter as live without body proof."""
    async with _same_ip_metrics_keys(tmp_path) as (client, keys):
        issued = await keys.aissue_key("agent-a")
        wrong = issued.secret.split(".", 1)[0] + ".tampered-body"
        for _ in range(Throttle.MAX_FAILURES):
            response = await client.get("/metrics", headers={"X-API-Key": wrong})
            assert response.status_code == 200, response.text
            assert "by_caller_total" not in response.text
        locked = await client.get("/metrics", headers={"X-API-Key": wrong})
        assert locked.status_code == 429, locked.text
        assert locked.json()["code"] == "key_verify_throttled"
        keys_door = await client.post(
            "/v1/keys", json={"label": "operator-a"}, headers={"X-API-Key": TEST_ADMIN_TOKEN}
        )
        assert keys_door.status_code == 429, keys_door.text


async def test_a_cooling_admin_bucket_precedes_a_cold_live_caller_key(tmp_path):
    """Documented residual (#2387): an armed admin cooldown refuses a cold caller key first."""
    async with _same_ip_metrics_keys(tmp_path) as (client, keys):
        issued = await keys.aissue_key("agent-a")
        throttle = shared_throttle()
        for _ in range(Throttle.MAX_FAILURES):
            await throttle.arecord_admin_failure("198.51.100.8")
        response = await client.get("/metrics", headers={"X-API-Key": issued.secret})
        assert response.status_code == 429, response.text
        assert response.json()["code"] == "key_verify_throttled"
