"""The register core is the one watch door both transports run: a registration
carrying a webhook target requires an authenticated caller (#1151), while a
poll-only registration keeps the anonymous bucket's existing behaviour."""

from __future__ import annotations

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.models.watch_create_request import WatchCreateRequest
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service.errors import AuthRefusal
from crawlutron.service.watch_cores import register_watch_core
from tests._policy_factories import UNRESTRICTED_HOST_POLICY

TARGET = "http://example.com/feed.xml"
INTERVAL = 900
TARGET_WEBHOOK = WebhookTarget.admit("https://watcher.example.com/hook", host_policy=UNRESTRICTED_HOST_POLICY)


def _registration() -> WatchCreateRequest:
    return WatchCreateRequest(url=TARGET, interval_seconds=INTERVAL)


async def test_an_anonymous_webhook_registration_is_refused_naming_authentication(watch_store):
    with pytest.raises(AuthRefusal) as refused:
        await register_watch_core(
            _registration(),
            watch_store,
            CrawlerSettings.from_mapping({}),
            CallerIdentity(),
            webhook_url=TARGET_WEBHOOK,
            interval_floor=60,
        )

    assert refused.value.code == "invalid_api_key"
    assert "API key" in refused.value.message
    assert "watch limit" not in refused.value.message.lower()
    assert await watch_store.alist_watches() == []


async def test_an_authenticated_webhook_registration_is_stored(watch_store):
    watch = await register_watch_core(
        _registration(),
        watch_store,
        CrawlerSettings.from_mapping({}),
        CallerIdentity(caller_id="key_a", authenticated=True),
        webhook_url=TARGET_WEBHOOK,
        interval_floor=60,
    )

    assert watch.webhook_url == "https://watcher.example.com/hook"
    assert watch.owner == "key_a"


async def test_an_anonymous_poll_only_registration_keeps_the_shared_bucket(watch_store):
    watch = await register_watch_core(
        _registration(),
        watch_store,
        CrawlerSettings.from_mapping({}),
        CallerIdentity(),
        webhook_url=None,
        interval_floor=60,
    )

    assert watch.webhook_url is None
    assert watch.owner == ""
