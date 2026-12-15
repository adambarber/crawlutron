"""Ordering proof: the webhook probe runs before admission inserts the caller's row.

A wall-clock assertion cannot state this: with spare concurrency nothing contends, and
with none the second request is refused on quota.
"""

import asyncio

from crawlutron.storage.job_store import CrawlJobState
from tests._admission_hooks import parked_insert
from tests._clocks import await_signalled
from tests.factories.client import quota_client


async def test_webhook_probe_completes_before_the_admit_insert(tmp_path, monkeypatch):
    """The probe runs before the admit transaction, so it cannot hold the admit lock."""
    events: list[str] = []
    probe_entered = asyncio.Event()
    release_probe = asyncio.Event()
    inserted_after: list[tuple[str, ...]] = []

    async def parked_probe(webhook_url: str, *, host_policy: object = None) -> None:
        events.append("probe_entered")
        probe_entered.set()
        await release_probe.wait()
        events.append("probe_done")

    monkeypatch.setattr("crawlutron.service.webhooks.validate_webhook_url_async", parked_probe)

    async def release_when_parked() -> None:
        """Hold the request at the probe until it is provably the one being waited on."""
        await await_signalled(probe_entered, "the webhook probe to be entered")
        release_probe.set()

    async with quota_client(tmp_path) as (client, store, _results, keys):

        def _sample(job: CrawlJobState) -> None:
            events.append("insert")

        monkeypatch.setattr(
            store,
            "acreate_single_shot",
            parked_insert(store, before=lambda: inserted_after.append(tuple(events)), observe=_sample),
        )
        issued = await keys.aissue_key("agent-a", max_concurrency=2)
        _released, response = await asyncio.gather(
            release_when_parked(),
            client.post(
                "/v1/crawl",
                json={
                    "url": "http://example.com/",
                    "async_mode": True,
                    "policy": {"limits": {"max_pages": 10}},
                    "webhook_url": "https://webhook.example.com/cb",
                },
                headers={"X-API-Key": issued.secret},
            ),
        )

    assert inserted_after == [("probe_entered", "probe_done")], (
        "admission inserted the caller's row before the webhook probe finished; "
        f"insert entered with {inserted_after} recorded, full order: {events}"
    )
    assert response.status_code == 202, response.text
    assert events[:3] == ["probe_entered", "probe_done", "insert"], (
        "the webhook probe must finish before admission counts the caller's rows and "
        f"slots; observed order: {events[:4]}"
    )


async def test_a_refused_webhook_never_reaches_admission(tmp_path, monkeypatch):
    """The probe is awaited, not scheduled: its refusal stops the request before any
    slot or job row exists, so a scheduled probe would leave both behind."""
    probe_entered = asyncio.Event()

    async def refusing_probe(webhook_url: str, *, host_policy: object = None) -> None:
        probe_entered.set()
        raise ValueError("webhook target refused")

    monkeypatch.setattr("crawlutron.service.webhooks.validate_webhook_url_async", refusing_probe)

    async with quota_client(tmp_path) as (client, store, _results, keys):
        issued = await keys.aissue_key("agent-a", max_concurrency=2)
        response = await client.post(
            "/v1/crawl",
            json={
                "url": "http://example.com/",
                "async_mode": True,
                "policy": {"limits": {"max_pages": 10}},
                "webhook_url": "https://webhook.example.com/cb",
            },
            headers={"X-API-Key": issued.secret},
        )
        await await_signalled(probe_entered, "the webhook probe to be entered")
        active = await store.aactive_count_for_caller("agent-a")

    assert response.status_code == 422, response.text
    assert active == 0, "a refused webhook still reserved the caller's slot or a job row"
