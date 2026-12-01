"""Ordering proof: the webhook probe runs before admission reserves the caller's slot.

A wall-clock assertion cannot state this: with spare concurrency nothing
contends, and with none the second request is refused on quota.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import cast
from unittest.mock import patch

from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
from tests._clocks import await_signalled
from tests.factories.client import quota_client

_reserve = cast("Callable[..., Awaitable[object]]", CallerConcurrencyTracker.reserve)


async def test_webhook_probe_completes_before_admission_is_entered(tmp_path, monkeypatch):
    """The probe runs before admission reserves the slot, so it cannot hold the lock."""
    events: list[str] = []
    probe_entered = asyncio.Event()
    release_probe = asyncio.Event()
    reserved_after: list[tuple[str, ...]] = []

    async def parked_probe(webhook_url: str, *, host_policy: object = None) -> None:
        events.append("probe_entered")
        probe_entered.set()
        await release_probe.wait()
        events.append("probe_done")

    async def recording_reserve(self: object, *args: object, **kwargs: object) -> object:
        # Sampled inside the reserve call: the request coroutine reaches admission
        # without yielding first, so this snapshot is the ordering, not a guess.
        reserved_after.append(tuple(events))
        events.append("reserve")
        return await _reserve(self, *args, **kwargs)

    monkeypatch.setattr("crawlutron.service.webhooks.validate_webhook_url_async", parked_probe)

    async def release_when_parked() -> None:
        """Hold the request at the probe until it is provably the one being waited on."""
        await await_signalled(probe_entered, "the webhook probe to be entered")
        release_probe.set()

    with patch.object(CallerConcurrencyTracker, "reserve", recording_reserve):
        async with quota_client(tmp_path) as (client, _store, _results, keys):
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

    assert reserved_after == [("probe_entered", "probe_done")], (
        "admission reserved the caller's slot before the webhook probe finished; "
        f"reserve entered with {reserved_after} recorded, full order: {events}"
    )
    assert response.status_code == 202, response.text
    assert events[:3] == ["probe_entered", "probe_done", "reserve"], (
        "the webhook probe must finish before admission reserves the caller's "
        f"slot; observed order: {events[:4]}"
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
