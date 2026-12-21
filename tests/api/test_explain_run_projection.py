"""F1 crawl forensics: retrospective explain projection, pagination, limits.

Page slicing projects only the requested window; caps report recorded stats
without materializing accumulator history.
"""

from __future__ import annotations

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


async def test_out_of_slice_page_is_not_projected(tmp_path):
    """Kills projecting every stored page before slicing; out-of-slice pages are invalid."""
    pages: list[dict[str, object]] = [
        page_record(ADMITTED_URL),
        page_record("https://example.com/b", classification="unknown_error", status="failed"),
    ]
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, "crawl_lazy_slice", pages)
        first = await get_json(client, "/v1/explain/crawl_lazy_slice", {"limit": 1, "offset": 0})
        second = await get_json(client, "/v1/explain/crawl_lazy_slice", {"limit": 1, "offset": 1})
    assert first["total_pages"] == 2
    assert len(first["pages"]) == 1  # project-all mutant would return both pages
    assert first["pages"][0]["original_url"] == ADMITTED_URL
    assert len(second["pages"]) == 1
    assert second["pages"][0]["original_url"] == "https://example.com/b"
    assert second["pages"][0]["classification"] == "unknown_error"


async def test_explain_run_never_materializes_accumulator_history(tmp_path, monkeypatch):
    """Kills reading the stored crawl's page/visited tables for a bounded explain page."""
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


async def test_row_state_for_caller_missing_returns_none(job_store):
    """Kills reading accumulator history when the owner row is missing."""
    assert await job_store.arow_state_for_caller("missing-request", "owner") is None


async def test_explain_run_result_store_less_reads_row_state_only(tmp_path, monkeypatch):
    """Kills reading read_visited/read_results when only the job row exists."""
    async with _explain_isolated(tmp_path) as (client, job_store, result_store):
        await seed_job(
            job_store,
            "crawl_row_state",
            [page_record(ADMITTED_URL)],
            stats={"total_crawled": 1, "total_failed": 0},
        )
        stored = await job_store.aload("crawl_row_state")
        assert stored is not None
        await result_store.aput("crawl_row_state", stored.results[0], owner="")
        reached = spy_on_history_reads(monkeypatch)
        response = await client.get("/v1/explain/crawl_row_state")
        assert response.status_code == 200, response.text
        assert reached == [], "explain materialized the crawl's accumulator tables"
        assert response.json()["caps"]["recorded"] is True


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
    """Kills trusting bool/string/non-finite extraction timings."""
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
        "status": "success",
        "classification": "rendered",
        "address_class": "not-an-address",
        "admission": {"admitted": True, "classification": None, "rule": None},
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


@pytest.mark.parametrize(("limit", "offset"), [(0, 0), (101, 0), (0, -1)])
def test_explain_run_request_rejects_out_of_bounds_limit_offset(limit, offset):
    """Kills the MCP request model accepting out-of-bounds pagination."""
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
