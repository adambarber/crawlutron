"""One-shot crawl webhook delivery requires an authenticated caller (#1151).

The REST door is the only crawl delivery entry point (MCP refuses the field);
an anonymous caller carrying ``webhook_url`` is refused 401 before quota or a job.
"""

from __future__ import annotations

from httpx import Response

from tests._assertions import completed_crawl, poll_webhook_delivery
from tests._async_harnesses import CrawlApi, issue_key
from tests._async_harnesses import crawl_api as _crawl_api
from tests._fetcher_factories import make_crawl_payload
from tests._webhook_doubles import recorded_webhook_posts

# The fixture lives beside the harness that owns it; rebinding here is how pytest sees it.
crawl_api = _crawl_api

WEBHOOK = "https://webhook.example.com/sink"


def _assert_auth_refusal(response: Response) -> None:
    """The 401 auth envelope, and only that reason: not quota, not validation."""
    assert response.status_code == 401, response.text
    body = response.json()
    assert body["code"] == "invalid_api_key", body
    message = body["message"]
    assert "API key" in message
    assert "quota" not in message.lower()
    assert "limit" not in message.lower()


async def test_anonymous_webhook_crawl_is_refused_naming_authentication(crawl_api: CrawlApi):
    """The plain shape (no async_mode): webhook_url alone must not be accepted."""
    response = await crawl_api.client.post("/v1/crawl", json=crawl_api.payload(webhook_url=WEBHOOK))

    _assert_auth_refusal(response)


async def test_anonymous_async_webhook_crawl_is_refused_naming_authentication(crawl_api: CrawlApi):
    """The async shape crosses the same door and earns the same refusal."""
    response = await crawl_api.client.post(
        "/v1/crawl", json=crawl_api.payload(async_mode=True, webhook_url=WEBHOOK)
    )

    _assert_auth_refusal(response)


async def test_the_auth_refusal_precedes_the_page_quota(crawl_api: CrawlApi):
    """401, never 429: the same over-quota request answers quota without a webhook."""
    over_quota = {"limits": {"max_pages": 101}}
    with_webhook = await crawl_api.client.post(
        "/v1/crawl", json=crawl_api.payload(webhook_url=WEBHOOK) | {"policy": over_quota}
    )
    _assert_auth_refusal(with_webhook)

    without_webhook = await crawl_api.client.post(
        "/v1/crawl", json=crawl_api.payload() | {"policy": over_quota}
    )
    assert without_webhook.status_code == 429, without_webhook.text
    assert without_webhook.json()["code"] == "quota_exceeded"


async def test_an_empty_webhook_url_is_a_validation_refusal_before_the_auth_check(
    crawl_api: CrawlApi,
):
    """The URL door owns the empty string: 422, not the auth refusal."""
    response = await crawl_api.client.post("/v1/crawl", json=crawl_api.payload(webhook_url=""))

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation_error"


async def test_an_http_webhook_url_is_a_validation_refusal_before_the_auth_check(
    crawl_api: CrawlApi,
):
    """A non-https target is refused by the same URL door, never delivered."""
    response = await crawl_api.client.post(
        "/v1/crawl", json=crawl_api.payload(webhook_url="http://webhook.example.com/sink")
    )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation_error"


async def test_an_authenticated_webhook_crawl_still_delivers(
    crawl_api: CrawlApi, monkeypatch, override_settings
):
    """The quiet twin: an issued key proceeds exactly as before and the POST lands."""
    override_settings(key_admin_token="test-admin-token")
    recorded = recorded_webhook_posts(monkeypatch)
    secret = await issue_key(crawl_api.client)
    response = await crawl_api.client.post(
        "/v1/crawl",
        json=crawl_api.payload(webhook_url=WEBHOOK),
        headers={"X-API-Key": secret},
    )
    assert response.status_code == 202, response.text
    assert response.json()["status_url"]

    delivered = await poll_webhook_delivery(recorded)
    assert delivered["submitted_count"] == 1


async def test_an_anonymous_crawl_without_a_webhook_still_runs(crawl_api: CrawlApi):
    """The other quiet twin: no webhook, no new refusal -- the anonymous crawl runs."""
    body = await completed_crawl(crawl_api.client, make_crawl_payload(f"{crawl_api.base}/"))

    assert body["success"] is True
