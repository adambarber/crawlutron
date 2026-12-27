"""F1 crawl forensics: owner-scoped GET /v1/explain/{request_id}.

Admission/refusal projection maps each stored classification to an exact
admitted flag, classification, and rule; pre-dispatch classes derive from the taxonomy.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest

from crawlutron.storage.job_store import JobStatus
from crawlutron.vocabulary.taxonomy import CrawlClassification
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


#: Literal expected projection for every stored classification: classification ->
#: (stored_status, admitted, rule). Independent of the production lookup tables.
_ADMISSION_TABLE: dict[str, tuple[str, bool, str | None]] = {
    "rendered": ("success", True, None),
    "captcha_detected": ("blocked", True, None),
    "bot_challenge_detected": ("blocked", True, None),
    "access_denied": ("blocked", True, None),
    "login_required": ("blocked", True, None),
    "paywall_detected": ("blocked", True, None),
    "rate_limited": ("blocked", True, None),
    "cookie_consent_required": ("blocked", True, None),
    "javascript_required": ("blocked", True, None),
    "unsupported_browser": ("blocked", True, None),
    "geolocation_blocked": ("blocked", True, None),
    "waf_challenge_detected": ("blocked", True, None),
    "not_found": ("failed", True, None),
    "site_error": ("failed", True, None),
    "gone": ("failed", True, None),
    "binary_no_text": ("failed", True, None),
    "robots_disallowed": ("skipped", False, "robots.disallow"),
    "navigation_timeout": ("retry_exhausted", True, None),
    "browser_crash": ("failed", True, None),
    "network_error": ("failed", True, None),
    "connection_error": ("failed", True, None),
    "http_status_error": ("failed", True, None),
    "url_budget_exceeded": ("failed", True, None),
    "browser_pool_exhausted": ("failed", True, None),
    "circuit_breaker_open": ("failed", True, None),
    "admission_stalled": ("failed", False, "admission.stalled"),
    "payload_too_large": ("failed", True, None),
    "too_many_redirects": ("failed", True, None),
    "http_error": ("failed", True, None),
    "value_error": ("failed", True, None),
    "tls_error": ("failed", True, None),
    "dns_error": ("failed", True, None),
    "invalid_url": ("disallowed", False, "evidence_incomplete"),
    "unsupported_scheme": ("disallowed", False, "evidence_incomplete"),
    "private_network_target": ("disallowed", False, "evidence_incomplete"),
    "host_denied": ("disallowed", False, "hosts.denied"),
    "host_not_allowed": ("disallowed", False, "hosts.allowed"),
    "userinfo_refused": ("disallowed", False, "evidence_incomplete"),
    "unknown_error": ("failed", True, None),
    "not_modified": ("success", True, None),
    "contract_unsatisfied": ("failed", True, None),
}


def test_classification_expectation_table_covers_the_taxonomy():
    """Kills a literal classification table missing or inventing a taxonomy member."""
    assert set(_ADMISSION_TABLE) == {member.value for member in CrawlClassification}
    assert len(_ADMISSION_TABLE) == 41


async def test_every_stored_classification_has_exact_admission_projection():
    """Kills fabricating admitted=true for pre-dispatch pages or misclassifying stored rows."""
    async with serve_fresh_app() as (app, client):
        for classification, (status, _admitted, _rule) in _ADMISSION_TABLE.items():
            page = page_record(
                "https://example.com/predispatch",
                classification=classification,
                status=status,
            )
            page["diagnostics"] = {"extraction_ms": 0}
            await seed_job(app.state.job_store, f"crawl_{classification}", [page])
        for classification, (status, admitted, rule) in _ADMISSION_TABLE.items():
            body = await get_json(client, f"/v1/explain/crawl_{classification}")
            projected = body["pages"][0]
            assert projected["status"] == status, classification
            assert projected["classification"] == classification, classification
            assert projected["admission"] == {
                "admitted": admitted,
                "classification": None if admitted else classification,
                "rule": rule,
            }, classification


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
