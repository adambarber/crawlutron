"""SDK explain/explain_run mirrors and query encoding, through public client doors."""

from __future__ import annotations

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync


def _client(handler) -> CrawlutronClient:
    return CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test")


def test_sync_explain_sends_query_knobs():
    """Kills dropping url/check_robots/scope/max_pages/occupied_pages from the SDK query."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.path == "/v1/explain"
        assert dict(request.url.params) == {
            "url": "https://example.com/a",
            "check_robots": "true",
            "scope": "https://example.com/",
            "max_pages": "5",
            "occupied_pages": "2",
        }
        return httpx.Response(
            200,
            json={
                "url": "https://example.com/a",
                "canonical_url": "https://example.com/a",
                "would_fetch": True,
                "refusal": None,
                "checks": [],
                "strategy_forecast": {},
            },
        )

    client = CrawlutronClientSync(transport=httpx.MockTransport(handler), base_url="http://test")
    try:
        response = client.explain(
            "https://example.com/a",
            True,
            scope="https://example.com/",
            max_pages=5,
            occupied_pages=2,
        )
    finally:
        client.close()
    assert response.would_fetch is True


@pytest.mark.asyncio
async def test_async_explain_run_quotes_request_id_and_pages():
    """Kills unquoted request ids and dropped limit/offset on the SDK run door."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.startswith(b"/v1/explain/a%2Fb")
        assert dict(request.url.params) == {"limit": "2", "offset": "1"}
        return httpx.Response(
            200,
            json={
                "request_id": "a/b",
                "total_pages": 0,
                "offset": 1,
                "limit": 2,
                "next_offset": None,
                "pages": [],
                "caps": {
                    "recorded": False,
                    "max_pages": None,
                    "max_depth": None,
                    "max_discovered_links": None,
                    "total_discovered": 0,
                    "total_crawled": 0,
                    "total_failed": 0,
                    "cap_truncated": False,
                    "cap_frontier": False,
                    "cap_overcommitted": 0,
                },
            },
        )

    client = _client(handler)
    try:
        response = await client.explain_run("a/b", limit=2, offset=1)
    finally:
        await client.aclose()
    assert response.request_id in {"a/b", "a%2Fb"}
