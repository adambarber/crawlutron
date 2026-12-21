"""F1 crawl forensics: retrospective explain projection, pagination, limits.

Page slicing projects only the requested window; caps report recorded stats
without materializing accumulator history.
"""

from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

from crawlutron.models.explain_run_request import ExplainRunRequest
from tests._api_harnesses import spy_on_history_reads
from tests._explain_fixtures import (
    ADMITTED_URL,
    _explain_isolated,
    get_json,
    page_record,
    seed_job,
)
from tests._job_harnesses import raw_job_row
from tests._log_sink import ESCAPED_FIELD, HOSTILE_FIELD

_ADMITTED_PAGE_FIELDS = {
    "status": "success",
    "classification": "rendered",
    "address_class": "not-an-address",
    "admission": {"admitted": True, "classification": None, "rule": None},
}

_UNCORRUPTED_CAPS_FIELDS = {
    "max_pages": None,
    "max_depth": None,
    "max_discovered_links": None,
    "total_discovered": None,
    "total_crawled": None,
    "total_failed": None,
    "cap_truncated": None,
    "cap_frontier": None,
    "cap_overcommitted": None,
}


async def test_retrospective_run_is_size_capped_and_paginated(tmp_path):
    """Kills returning the whole record on every page or misreporting next_offset."""
    pages = [page_record(f"https://example.com/{index}") for index in range(3)]
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, "crawl_pages", pages)
        first = await get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 0})
        last = await get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 2})
        beyond = await get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 9})
    assert first["total_pages"] == 3 and first["limit"] == 1
    assert [page["original_url"] for page in first["pages"]] == ["https://example.com/0"]
    assert first["next_offset"] == 1
    assert last["next_offset"] is None
    assert last["pages"][0]["original_url"] == "https://example.com/2"
    assert beyond["pages"] == [] and beyond["next_offset"] is None


async def test_out_of_slice_invalid_page_is_not_projected(tmp_path):
    """Kills projecting every stored page before slicing; out-of-slice page is invalid."""
    pages: list[dict[str, object]] = [
        page_record(ADMITTED_URL),
        {**page_record("https://example.com/b"), "status": "not_a_real_status"},
    ]
    expected_page = {
        "original_url": ADMITTED_URL,
        "normalized_url": ADMITTED_URL,
        "final_url": ADMITTED_URL,
        **_ADMITTED_PAGE_FIELDS,
        "attempts": [
            {
                "strategy": "HTTP_DECLARED_CRAWLER",
                "status": "success",
                "classification": "rendered",
                "http_status": 200,
                "content_type": "text/html",
                "elapsed_ms": 9,
                "error": None,
                "address_class": "not-an-address",
            }
        ],
        "extraction_ms": 12,
    }
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, "crawl_lazy_slice", pages)
        response = await client.get("/v1/explain/crawl_lazy_slice", params={"limit": 1, "offset": 0})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_pages"] == 2
    assert body["pages"] == [expected_page]
    assert body["next_offset"] == 1


async def test_explain_run_reads_row_state_without_accumulator_history(tmp_path, monkeypatch):
    """Kills reading accumulator history; row-only caps still report recorded."""
    async with _explain_isolated(tmp_path) as (client, job_store, result_store):
        await seed_job(
            job_store,
            "crawl_narrow",
            [page_record(ADMITTED_URL)],
            stats={"total_crawled": 1, "total_failed": 0},
        )
        stored = await job_store.aload("crawl_narrow")
        assert stored is not None
        await result_store.aput("crawl_narrow", stored.results[0], owner="")
        reached = spy_on_history_reads(monkeypatch)
        response = await client.get("/v1/explain/crawl_narrow")
        assert response.status_code == 200, response.text
        assert reached == [], "explain materialized the crawl's accumulator tables"
        assert response.json()["caps"]["recorded"] is True


async def test_row_state_for_caller_missing_returns_none(job_store):
    """Kills reading accumulator history when the owner row is missing."""
    assert await job_store.arow_state_for_caller("missing-request", "owner") is None


async def test_row_state_for_caller_corrupt_policy_returns_none_and_logs_redacted(job_store, caplog):
    """Kills returning a corrupt row or logging its hostile id and parse error raw."""
    await job_store.acreate_single_shot("crawl_hostile_row", "https://example.com/", {})
    with raw_job_row(job_store) as connection:
        connection.execute(
            "UPDATE crawl_jobs SET job_id = ?, policy = ? WHERE job_id = ?",
            (HOSTILE_FIELD, "${not json", "crawl_hostile_row"),
        )
    with caplog.at_level(logging.WARNING):
        assert await job_store.arow_state_for_caller(HOSTILE_FIELD, "") is None
    records = [r for r in caplog.records if r.getMessage() == "job_store_load_corrupt"]
    assert len(records) == 1
    warning = records[0]
    assert warning.__dict__["job_id"] == ESCAPED_FIELD
    assert "\r" not in warning.__dict__["job_id"] and "\n" not in warning.__dict__["job_id"]
    assert warning.__dict__["error"] == "Expecting value: line 1 column 1 (char 0)"


async def test_corrupt_stored_policy_projects_unrecorded_caps_and_redacted_warning(tmp_path, caplog):
    """Kills crashing on a corrupt policy row or claiming caps were recorded."""
    async with _explain_isolated(tmp_path) as (client, job_store, result_store):
        await seed_job(job_store, "crawl_corrupt_policy", [page_record(ADMITTED_URL)])
        stored = await job_store.aload("crawl_corrupt_policy")
        assert stored is not None
        await result_store.aput("crawl_corrupt_policy", stored.results[0], owner="")
        with raw_job_row(job_store) as connection:
            connection.execute(
                "UPDATE crawl_jobs SET policy = ? WHERE job_id = ?",
                ("{not json", "crawl_corrupt_policy"),
            )
        with caplog.at_level(logging.WARNING):
            response = await client.get("/v1/explain/crawl_corrupt_policy")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["caps"] == {"recorded": False, **_UNCORRUPTED_CAPS_FIELDS}
    assert body["pages"][0]["original_url"] == ADMITTED_URL
    assert body["pages"][0]["classification"] == "rendered"
    warning = next(r for r in caplog.records if r.getMessage() == "job_store_load_corrupt")
    assert warning.__dict__["job_id"] == "crawl_corrupt_policy"
    assert warning.__dict__["error"] == (
        "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"
    )
    assert "\n" not in warning.__dict__["error"]


async def test_malformed_stored_url_projects_not_an_address(tmp_path):
    """Kills letting a malformed stored URL raise out of the address-class projection."""
    page = page_record("http://[::1", extraction_ms=0)
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, "crawl_malformed_url", [page])
        response = await client.get("/v1/explain/crawl_malformed_url")
    assert response.status_code == 200, response.text
    projected = response.json()["pages"][0]
    assert projected["original_url"] == "http://[::1"
    assert projected["address_class"] == "not-an-address"
    assert projected["attempts"][0]["address_class"] == "not-an-address"


@pytest.mark.parametrize(
    ("request_id", "extraction_ms", "expected"),
    [
        ("crawl_timing_bool", True, None),
        ("crawl_timing_str", "1.5", None),
        ("crawl_timing_int", 12, 12),
        ("crawl_timing_zero", 0, 0),
    ],
)
async def test_extraction_ms_projection_rejects_non_numeric(tmp_path, request_id, extraction_ms, expected):
    """Kills trusting bool/string extraction timings."""
    page = page_record("https://example.com/timing", extraction_ms=0)
    page["diagnostics"] = {"extraction_ms": extraction_ms}
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, request_id, [page])
        body = await get_json(client, f"/v1/explain/{request_id}")
    assert body["pages"][0]["extraction_ms"] == expected


async def test_missing_url_fields_project_not_an_address(tmp_path):
    """Kills crashing or fabricating an address class when every URL field is missing."""
    page: dict[str, object] = {
        "original_url": "",
        "normalized_url": None,
        "final_url": None,
        "status": "success",
        "classification": "rendered",
        "selected_strategy": "HTTP_DECLARED_CRAWLER",
        "attempted_strategies": [],
        "diagnostics": {"extraction_ms": 0},
        "error": None,
    }
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, "crawl_missing_url", [page])
        body = await get_json(client, "/v1/explain/crawl_missing_url")
    assert body["pages"][0] == {
        "original_url": "",
        "normalized_url": None,
        "final_url": None,
        **_ADMITTED_PAGE_FIELDS,
        "attempts": [],
        "extraction_ms": 0,
    }


@pytest.mark.parametrize(
    ("limit", "offset", "status"),
    [(1, 0, 200), (100, 0, 200), (0, 0, 422), (101, 0, 422), (-1, 0, 422), (True, 0, 422), (0, True, 422)],
)
async def test_explain_run_limit_offset_boundaries(tmp_path, limit, offset, status):
    """Kills dropping REST limit/offset bounds or letting bools ride as ints."""
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, "crawl_boundary", [page_record(ADMITTED_URL)])
        response = await client.get("/v1/explain/crawl_boundary", params={"limit": limit, "offset": offset})
    assert response.status_code == status, response.text
    if status == 422:
        assert response.json()["code"] == "validation_error"


@pytest.mark.parametrize(("limit", "offset"), [(1, 0), (100, 0)])
def test_explain_run_request_accepts_bounded_limit_offset(limit, offset):
    """Kills the MCP request model refusing a valid in-bounds pagination pair."""
    payload = ExplainRunRequest(request_id="x", limit=limit, offset=offset)
    assert (payload.limit, payload.offset) == (limit, offset)


def test_explain_run_request_defaults_limit_offset():
    """Kills a default limit/offset drifting from the declared job-list defaults."""
    payload = ExplainRunRequest(request_id="x")
    assert (payload.limit, payload.offset) == (20, 0)


@pytest.mark.parametrize(
    ("limit", "offset"),
    [(0, 0), (101, 0), (0, -1), (True, 0), (0, True)],
    ids=["limit-zero", "limit-over", "offset-negative", "limit-bool", "offset-bool"],
)
def test_explain_run_request_rejects_out_of_bounds_limit_offset(limit, offset):
    """Kills the MCP request model accepting out-of-bounds or boolean pagination."""
    with pytest.raises(ValidationError):
        ExplainRunRequest(request_id="x", limit=limit, offset=offset)


async def test_real_crawl_records_extraction_ms_in_diagnostics(async_client, base_url):
    """Kills dropping extraction_ms from the crawl result diagnostics."""
    from tests._assertions import completed_crawl, wire_member, wire_result
    from tests._fetcher_factories import make_crawl_payload

    crawled = await completed_crawl(async_client, make_crawl_payload(base_url))
    diagnostics = wire_member(wire_result(crawled, 0), "diagnostics")
    extraction_ms = diagnostics["extraction_ms"]
    assert isinstance(extraction_ms, int) and extraction_ms >= 0
