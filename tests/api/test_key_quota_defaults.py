"""A stored key quota is never ambiguous: omitted materialises, zero is unbounded.

The keys door is the only place "omitted" exists, so the default has one home
there; admission then reads a stored 0 as the model's no-cap sentinel.
"""

from __future__ import annotations

from typing import TypedDict

import pytest

from crawlutron.models.json_value import JsonValue
from crawlutron.vocabulary.limits import DEFAULT_MAX_PAGES
from tests._api_harnesses import stored_request as _stored_request
from tests.factories.client import post_crawl, quota_client

_ADMIN = {"X-API-Key": "test-admin-token"}


class _IssuedKey(TypedDict):
    key_id: str
    secret: str
    max_pages: int


async def _issue(client, body: dict[str, JsonValue]) -> _IssuedKey:
    response = await client.post("/v1/keys", json=body, headers=_ADMIN)
    assert response.status_code == 201, response.text
    return response.json()


async def test_a_key_issued_without_max_pages_stores_the_default(tmp_path):
    async with quota_client(tmp_path) as (client, store, _results, keys):
        issued = await _issue(client, {"label": "agent-default"})
        assert issued["max_pages"] == 100, "the public default is 100; pin the literal, not the constant"
        record = await keys.aget_for_id(issued["key_id"])
        assert record is not None
        assert record.max_pages == DEFAULT_MAX_PAGES
        response = await post_crawl(client, max_pages=None, key=issued["secret"])
        stored = await _stored_request(store, response)
        assert stored.policy.limits.max_pages == DEFAULT_MAX_PAGES


async def test_a_key_issued_with_an_explicit_zero_is_unbounded_at_the_door(tmp_path):
    async with quota_client(tmp_path) as (client, store, _results, keys):
        issued = await _issue(client, {"label": "agent-unbounded", "max_pages": 0})
        assert issued["max_pages"] == 0
        record = await keys.aget_for_id(issued["key_id"])
        assert record is not None
        assert record.max_pages == 0
        response = await post_crawl(client, max_pages=None, key=issued["secret"])
        stored = await _stored_request(store, response)
        assert stored.policy.limits.max_pages == 0


async def test_a_key_issued_with_an_explicit_zero_admits_a_one_page_request(tmp_path):
    """Unlimited is neither deny-all nor a default: a 1-page request still admits."""
    async with quota_client(tmp_path) as (client, store, _results, _keys):
        issued = await _issue(client, {"label": "agent-unbounded-one", "max_pages": 0})
        response = await post_crawl(client, max_pages=1, key=issued["secret"])
        stored = await _stored_request(store, response)
        assert stored.policy.limits.max_pages == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [("max_pages", -1), ("max_pages", True), ("max_pages", 1.5), ("max_concurrency", True)],
    ids=["pages_negative", "pages_bool", "pages_fractional", "concurrency_bool"],
)
async def test_a_quota_the_key_model_cannot_represent_is_refused_at_the_door(tmp_path, field, value):
    """A refused quota names its field: not a 201, not a silent bool-to-1."""
    async with quota_client(tmp_path) as (client, _store, _results, keys):
        response = await client.post("/v1/keys", json={"label": "agent-bad", field: value}, headers=_ADMIN)
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "validation_error"
        assert body["details"]["errors"][0]["loc"] == ["body", field]
        assert await keys.alist_keys() == []


async def test_a_bounded_key_refuses_a_crawl_past_its_bound(tmp_path):
    """End to end: a positive quota is enforced with the door's own numbers."""
    async with quota_client(tmp_path) as (client, _store, _results, _keys):
        issued = await _issue(client, {"label": "agent-three", "max_pages": 3})
        response = await post_crawl(client, max_pages=4, key=issued["secret"])
        assert response.status_code == 429
        assert response.json()["details"] == {"limit": 3, "requested": 4}


async def test_a_key_issued_with_a_page_bound_keeps_it(tmp_path):
    async with quota_client(tmp_path) as (client, store, _results, keys):
        issued = await _issue(client, {"label": "agent-five", "max_pages": 5})
        assert issued["max_pages"] == 5
        record = await keys.aget_for_id(issued["key_id"])
        assert record is not None
        assert record.max_pages == 5
        response = await post_crawl(client, max_pages=None, key=issued["secret"])
        stored = await _stored_request(store, response)
        assert stored.policy.limits.max_pages == 5
