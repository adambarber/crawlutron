"""F1 crawl forensics: owner-scoped GET /v1/explain/{request_id}.

Admission/refusal projection maps each stored classification to an exact
admitted flag, classification, and rule; pre-dispatch classes derive from the taxonomy.
"""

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
from tests._app_factory import serve_fresh_app
from tests._async_harnesses import issue_key
from tests._explain_fixtures import (
    ADMITTED_URL,
    EXPLAIN_SERVICE_ROUTERS,
    _explain_isolated,
    get_json,
    page_record,
    seed_job,
)
from tests._quota_harness import service_client

_KEYED_ROUTERS = {**EXPLAIN_SERVICE_ROUTERS, "crawl": crawl_router}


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


def expected_pre_dispatch_classifications() -> frozenset[CrawlClassification]:
    """Independent derivation: pre-dispatch means disallowed/skipped status or the stalled member."""
    names: set[str] = {
        member.value
        for member in CrawlClassification
        if status_for_classification(member.value) in {"disallowed", "skipped"}
    }
    names.add("admission_stalled")
    return frozenset(CrawlClassification(name) for name in names)


def test_pre_dispatch_classifications_are_exactly_derived():
    """Kills replacing the derived set with a hand list or empty set."""
    assert PRE_DISPATCH_CLASSIFICATIONS == expected_pre_dispatch_classifications()


def _expected_admission_rule(classification: CrawlClassification) -> str:
    """Independent rule expectation for one stored classification.

    stalled -> admission.stalled, robots -> robots.disallow, else refusal rule.
    """
    if classification is CrawlClassification.admission_stalled:
        return "admission.stalled"
    if classification is CrawlClassification.robots_disallowed:
        return "robots.disallow"
    return str(rule_for_refusal(classification.value))


@pytest.mark.parametrize("classification", sorted(CrawlClassification, key=str))
async def test_every_stored_classification_has_exact_admission_projection(
    classification: CrawlClassification,
):
    """Kills fabricating admitted=true for pre-dispatch pages or misclassifying stored classifications."""
    expected_pre_dispatch = expected_pre_dispatch_classifications()
    expected_admitted = classification not in expected_pre_dispatch
    expected_rule = None if expected_admitted else _expected_admission_rule(classification)
    status = status_for_classification(classification.value)
    page = page_record(
        "https://example.com/predispatch",
        classification=classification.value,
        status=status,
    )
    page["diagnostics"] = {"extraction_ms": 0}
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, f"crawl_{classification.value}", [page])
        body = await get_json(client, f"/v1/explain/crawl_{classification.value}")
    assert body["pages"][0]["admission"] == {
        "admitted": expected_admitted,
        "classification": None if expected_admitted else classification.value,
        "rule": expected_rule,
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


@pytest.mark.parametrize(
    ("classification", "rule"),
    [(None, "hosts.denied"), ("unknown_status", "hosts.denied")],
)
async def test_manifest_classification_none_or_unknown_projects_exact_values(tmp_path, classification, rule):
    """Kills fabricating a classification from a missing/unknown manifest decision."""
    manifest = {
        "decisions": [
            {
                "url": ADMITTED_URL,
                "verdict": "denied",
                "rule": "hosts.denied",
                "classification": classification,
            }
        ],
        "decisions_truncated": False,
        "decision_count": 1,
    }
    page = page_record(ADMITTED_URL, classification="rendered", status="success")
    async with _explain_isolated(tmp_path) as (client, job_store, _result_store):
        await seed_job(job_store, "crawl_manifest_unknown", [page], manifest=manifest)
        body = await get_json(client, "/v1/explain/crawl_manifest_unknown")
    assert body["pages"][0]["admission"] == {
        "admitted": False,
        "classification": None,
        "rule": rule,
    }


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
