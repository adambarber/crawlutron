"""F1 crawl forensics: owner-scoped retrospective GET /v1/explain/{request_id}."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest

from crawlutron.models.policy_manifest import rule_for_refusal
from crawlutron.storage.job_store import JobStatus
from crawlutron.vocabulary.taxonomy import (
    PRE_DISPATCH_CLASSIFICATIONS,
    CrawlClassification,
    status_for_classification,
)
from crawlutron_rest.api.crawl_router import router as crawl_router
from tests._api_harnesses import isolated_client, spy_on_history_reads
from tests._app_factory import serve_fresh_app
from tests._async_harnesses import issue_key
from tests._explain_fixtures import (
    ADMITTED_URL,
    EXPLAIN_SERVICE_ROUTERS,
    explain_router,
    get_json,
    page_record,
    seed_job,
)
from tests._quota_harness import service_client

_KEYED_ROUTERS = {**EXPLAIN_SERVICE_ROUTERS, "crawl": crawl_router}


@asynccontextmanager
async def _explain_isolated(tmp_path):
    """Serve an isolated explain router with job/result stores and keys."""
    async with isolated_client(tmp_path, routers={"explain": explain_router}) as (
        client,
        job_store,
        result_store,
        _keys,
    ):
        yield client, job_store, result_store


@asynccontextmanager
async def _keyed_explain_client(tmp_path):
    """Serve the keyed explain/crawl/keys/mcp routers with job and result stores."""
    async with service_client(tmp_path, routers=_KEYED_ROUTERS, with_results=True) as (
        client,
        job_store,
        keys,
    ):
        yield client, job_store, keys


async def _seed_forensics_job(job_store) -> None:
    manifest = {
        "decisions": [
            {
                "url": "https://blocked.test/x",
                "verdict": "denied",
                "rule": "hosts.denied",
                "classification": "host_denied",
            }
        ],
        "decisions_truncated": False,
        "decision_count": 1,
    }
    await seed_job(
        job_store,
        "crawl_forensics",
        [
            page_record("https://93.184.216.34/a", extraction_ms=12, pinned_ip="203.0.113.7"),
            page_record(
                "https://blocked.test/x",
                classification="host_denied",
                status="disallowed",
                extraction_ms=0,
                pinned_ip="203.0.113.8",
            ),
        ],
        manifest=manifest,
        stats={"total_crawled": 2, "total_failed": 1},
    )


async def test_retrospective_run_reports_pages_attempts_pins_extraction_and_caps():
    """Kills leaking a raw pinned IP, dropping extraction_ms, and fabricating cap zeros."""
    async with serve_fresh_app() as (app, client):
        await _seed_forensics_job(app.state.job_store)
        body = await get_json(client, "/v1/explain/crawl_forensics")
    assert body["request_id"] == "crawl_forensics"
    assert body["total_pages"] == 2
    assert body["offset"] == 0
    assert body["limit"] == 20
    assert body["next_offset"] is None
    first, second = body["pages"]
    assert first["classification"] == "rendered"
    assert first["address_class"] == "public"
    assert first["extraction_ms"] == 12
    assert first["admission"] == {"admitted": True, "classification": None, "rule": None}
    assert first["attempts"][0]["elapsed_ms"] == 9
    assert first["attempts"][0]["address_class"] == "public"
    assert second["admission"] == {
        "admitted": False,
        "classification": "host_denied",
        "rule": "hosts.denied",
    }
    assert second["address_class"] == "not-an-address"
    assert body["caps"] == {
        "recorded": True,
        "max_pages": 7,
        "max_depth": 3,
        "max_discovered_links": 11,
        "total_discovered": None,
        "total_crawled": 2,
        "total_failed": 1,
        "cap_truncated": None,
        "cap_frontier": None,
        "cap_overcommitted": None,
    }
    assert body["policy_manifest"]["decision_count"] == 1
    raw = json.dumps(body)
    assert "203.0.113.7" not in raw and "203.0.113.8" not in raw


async def test_whole_site_caps_report_recorded_stats(tmp_path):
    """Kills collapsing whole-site cap accounting into unrecorded nulls."""
    stats = {
        "total_discovered": 5,
        "total_crawled": 2,
        "total_failed": 1,
        "cap_truncated": 1,
        "cap_frontier": 0,
        "cap_overcommitted": 3,
    }
    async with _explain_isolated(tmp_path) as (client, job_store, result_store):
        await seed_job(
            job_store,
            "crawl_caps",
            [page_record(ADMITTED_URL)],
            whole_site=True,
            stats=stats,
        )
        stored = await job_store.aload("crawl_caps")
        assert stored is not None
        await result_store.aput("crawl_caps", stored.results[0], owner="")
        body = await get_json(client, "/v1/explain/crawl_caps")
    assert body["caps"] == {
        "recorded": True,
        "max_pages": 7,
        "max_depth": 3,
        "max_discovered_links": 11,
        "total_discovered": 5,
        "total_crawled": 2,
        "total_failed": 1,
        "cap_truncated": True,
        "cap_frontier": False,
        "cap_overcommitted": 3,
    }


async def test_retrospective_run_is_size_capped_and_paginated():
    """Kills returning the whole record on every page or misreporting next_offset."""
    pages = [page_record(f"https://example.com/{index}") for index in range(3)]
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, "crawl_pages", pages)
        first = await get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 0})
        last = await get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 2})
        beyond = await get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 9})
    assert first["total_pages"] == 3 and first["limit"] == 1
    assert [page["original_url"] for page in first["pages"]] == ["https://example.com/0"]
    assert first["next_offset"] == 1
    assert last["next_offset"] is None
    assert last["pages"][0]["original_url"] == "https://example.com/2"
    assert beyond["pages"] == [] and beyond["next_offset"] is None


async def test_out_of_slice_page_is_not_projected():
    """Kills projecting every stored page before slicing the requested page window."""
    pages: list[dict[str, object]] = [
        page_record(ADMITTED_URL),
        {"status": "success", "classification": "rendered"},
    ]
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, "crawl_lazy_slice", pages)
        body = await get_json(client, "/v1/explain/crawl_lazy_slice", {"limit": 1, "offset": 0})
    assert body["total_pages"] == 2
    assert [page["original_url"] for page in body["pages"]] == [ADMITTED_URL]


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


async def test_retrospective_owner_scoping_and_404_parity(tmp_path):
    """Kills owner filtering drift: foreign and unknown ids answer the replay door's exact 404."""
    async with _keyed_explain_client(tmp_path) as (client, job_store, keys):
        owner_secret = await issue_key(client)
        foreign_secret = await issue_key(client)
        record = await keys.averify_key(owner_secret)
        assert record is not None
        await seed_job(job_store, "crawl_owned", [page_record(ADMITTED_URL)], owner=record.key_id)
        await seed_job(job_store, "crawl_anonymous", [page_record(ADMITTED_URL)], owner="")
        owned = await client.get("/v1/explain/crawl_owned", headers={"X-API-Key": owner_secret})
        assert owned.status_code == 200, owned.text
        foreign = await client.get("/v1/explain/crawl_owned", headers={"X-API-Key": foreign_secret})
        replay_foreign = await client.get("/v1/crawl/crawl_owned", headers={"X-API-Key": foreign_secret})
        assert foreign.status_code == replay_foreign.status_code == 404
        assert foreign.json() == replay_foreign.json()
        keyed_anonymous = await client.get("/v1/explain/crawl_anonymous", headers={"X-API-Key": owner_secret})
        replay_anonymous = await client.get("/v1/crawl/crawl_anonymous", headers={"X-API-Key": owner_secret})
        assert keyed_anonymous.status_code == replay_anonymous.status_code == 404
        assert keyed_anonymous.json() == replay_anonymous.json()
        anonymous_owned = await client.get("/v1/explain/crawl_anonymous")
        assert anonymous_owned.status_code == 200, anonymous_owned.text
        anonymous_foreign = await client.get("/v1/explain/crawl_owned")
        replay_anonymous_foreign = await client.get("/v1/crawl/crawl_owned")
        assert anonymous_foreign.status_code == replay_anonymous_foreign.status_code == 404
        assert anonymous_foreign.json() == replay_anonymous_foreign.json()
        unknown = await client.get("/v1/explain/crawl_missing")
        replay_unknown = await client.get("/v1/crawl/crawl_missing")
        assert unknown.status_code == replay_unknown.status_code == 404
        assert unknown.json() == replay_unknown.json()


async def test_retrospective_pending_202_parity(tmp_path):
    """Kills a running explain diverging from the replay door's 202 envelope."""
    async with _keyed_explain_client(tmp_path) as (client, job_store, keys):
        owner_secret = await issue_key(client)
        record = await keys.averify_key(owner_secret)
        assert record is not None
        await seed_job(
            job_store,
            "crawl_running",
            [],
            owner=record.key_id,
            status=JobStatus.PENDING,
        )
        running = await client.get("/v1/explain/crawl_running", headers={"X-API-Key": owner_secret})
        replay_running = await client.get("/v1/crawl/crawl_running", headers={"X-API-Key": owner_secret})
        assert running.status_code == replay_running.status_code == 202, running.text
        assert running.json() == replay_running.json()


async def test_retrospective_admission_refusal_from_diagnostics_only():
    """Kills dropping admission_refusal diagnostics when the classification is admission_stalled."""
    page = page_record(
        "https://example.com/stalled",
        classification="admission_stalled",
        status="failed",
        extraction_ms=0,
    )
    page["diagnostics"] = {"admission_refusal": "oversize", "extraction_ms": 0}
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, "crawl_stalled", [page])
        body = await get_json(client, "/v1/explain/crawl_stalled")
    assert body["pages"][0]["admission"] == {
        "admitted": False,
        "classification": "oversize",
        "rule": "admission.stalled",
    }
    assert body["pages"][0]["extraction_ms"] == 0


def test_pre_dispatch_classifications_are_derived_and_cover_stalls():
    """Kills an empty or hand-curated pre-dispatch class set."""
    assert CrawlClassification.admission_stalled in PRE_DISPATCH_CLASSIFICATIONS
    assert all(
        member is CrawlClassification.admission_stalled
        or status_for_classification(member.value) in {"disallowed", "skipped"}
        for member in PRE_DISPATCH_CLASSIFICATIONS
    )


def _rule_for(classification: CrawlClassification) -> str:
    if classification is CrawlClassification.admission_stalled:
        return "admission.stalled"
    if classification is CrawlClassification.robots_disallowed:
        return "robots.disallow"
    return str(rule_for_refusal(classification.value))


@pytest.mark.parametrize("classification", sorted(PRE_DISPATCH_CLASSIFICATIONS, key=str))
async def test_every_pre_dispatch_classification_is_refused(classification: CrawlClassification):
    """Kills fabricating admitted=true for any derived pre-dispatch classification."""
    status = status_for_classification(classification.value)
    page = page_record("https://example.com/predispatch", classification=classification.value, status=status)
    page["diagnostics"] = {"extraction_ms": 0}
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, f"crawl_{classification.value}", [page])
        body = await get_json(client, f"/v1/explain/crawl_{classification.value}")
    assert body["pages"][0]["admission"] == {
        "admitted": False,
        "classification": classification.value,
        "rule": _rule_for(classification),
    }


async def test_truncated_manifest_and_legacy_null_still_refuse_admission_stalled():
    """Kills manifest-truncation and legacy-null fallthrough that reports a stall as admitted."""
    manifest = {
        "decisions": [
            {
                "url": "https://other.test/x",
                "verdict": "denied",
                "rule": "hosts.denied",
                "classification": "host_denied",
            }
        ],
        "decisions_truncated": True,
        "decision_count": 2000,
    }
    truncated = page_record(
        "https://example.com/stalled", classification="admission_stalled", status="failed"
    )
    truncated["diagnostics"] = {"extraction_ms": 0}
    legacy = page_record("https://example.com/legacy", classification="admission_stalled", status="failed")
    legacy["diagnostics"] = {"admission_refusal": None, "extraction_ms": 0}
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, "crawl_truncated", [truncated], manifest=manifest)
        await seed_job(app.state.job_store, "crawl_legacy", [legacy])
        truncated_body = await get_json(client, "/v1/explain/crawl_truncated")
        legacy_body = await get_json(client, "/v1/explain/crawl_legacy")
    expected = {
        "admitted": False,
        "classification": "admission_stalled",
        "rule": "admission.stalled",
    }
    assert truncated_body["pages"][0]["admission"] == expected
    assert legacy_body["pages"][0]["admission"] == expected


async def test_retrospective_refusal_classification_without_manifest():
    """Kills treating a stored invalid_url page as admitted."""
    page = page_record(
        "https://example.com/bad", classification="invalid_url", status="disallowed", extraction_ms=0
    )
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, "crawl_invalid", [page])
        body = await get_json(client, "/v1/explain/crawl_invalid")
    assert body["pages"][0]["admission"] == {
        "admitted": False,
        "classification": "invalid_url",
        "rule": "evidence_incomplete",
    }


async def test_real_crawl_records_extraction_ms_in_diagnostics(async_client, base_url):
    """Kills dropping extraction_ms from the crawl result diagnostics."""
    from tests._assertions import completed_crawl, wire_member, wire_result
    from tests._fetcher_factories import make_crawl_payload

    crawled = await completed_crawl(async_client, make_crawl_payload(base_url))
    diagnostics = wire_member(wire_result(crawled, 0), "diagnostics")
    extraction_ms = diagnostics["extraction_ms"]
    assert isinstance(extraction_ms, int) and extraction_ms >= 0
