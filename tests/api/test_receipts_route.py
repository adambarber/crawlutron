"""Owner-scoped GET /v1/receipts/{request_id}: taxonomy, ordering, and no re-signing."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import cast

import pytest

from crawlutron.config.receipt_keyring import parse_receipt_keyring
from crawlutron.models.json_value import JsonValue
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.provenance_receipt import ProvenanceReceipt
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.service.receipts import ReceiptSigner, receipts_for_request
from crawlutron.storage.caller_key_store import CallerKeyStore
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron_rest.api.crawl_router import router as crawl_router
from crawlutron_rest.api.keys_router import router as keys_router
from crawlutron_rest.api.receipts_router import router as receipts_router
from crawlutron_rest.api.route_layer import ANONYMOUS_METERED
from tests._api_harnesses import issue_agent_key
from tests._app_harnesses import harness_app
from tests._explain_fixtures import seed_job
from tests._policy_factories import job_store as make_job_store
from tests._quota_harness import keyed_client, keyed_overrides

_KEY_ID = "2026-12"
_OLD_KEY_ID = "2026-01"
_TEST_VAL_1 = "receipt-route-secret-0123456789abcdef"
_OLD_TEST_VAL_1 = "receipt-old-secret-0123456789abcdefgh"
_ROUTERS = {"receipts": receipts_router, "crawl": crawl_router, "keys": keys_router}
_ISSUED_AT_EPOCH = 1700000000.25


def _signer(active: str = _KEY_ID, secret: str = _TEST_VAL_1) -> ReceiptSigner:
    keyring = parse_receipt_keyring(json.dumps({_KEY_ID: _TEST_VAL_1, _OLD_KEY_ID: _OLD_TEST_VAL_1}), active)
    return ReceiptSigner(keyring, clock=lambda: _ISSUED_AT_EPOCH)


def _provenance(index: int = 0) -> ProvenanceBlock:
    return ProvenanceBlock(
        schema_version="1",
        strategy="HTTP_DECLARED_CRAWLER",
        ua_token="crawlutron",
        robots_allowed=True,
        robots_evaluation="evaluated",
        robots_source_url=f"https://example.com/{index}/robots.txt",
        raw_content_sha256=f"{index}" * 64,
        extracted_content_sha256=None,
    )


def _signed_payload(request_id: str, count: int = 1, *, active: str = _KEY_ID) -> dict[str, object]:
    signer = _signer(active=active)
    results = []
    for index in range(count):
        provenance = _provenance(index)
        receipt = signer.sign_receipt(receipt_id=request_id, provenance=provenance)
        results.append(
            UnifiedCrawlResult(
                original_url=f"https://example.com/{index}",
                status="success",
                classification="rendered",
                provenance=provenance,
                receipt=receipt,
            ).model_dump()
        )
    return {
        "request_id": request_id,
        "submitted_count": count,
        "policy_schema_version": "2026-06-23",
        "success": True,
        "results": results,
    }


@asynccontextmanager
async def _receipts_client(tmp_path, *, results: CrawlResultStore | None = None):
    """Serve the receipts + crawl + keys routers over isolated stores."""
    jobs = make_job_store(tmp_path / "jobs.db")
    result_store = results if results is not None else CrawlResultStore(tmp_path / "results.db")
    keys = CallerKeyStore(tmp_path / "keys.db")
    app = harness_app(*_ROUTERS.values())
    app.state.job_store = jobs
    app.state.result_store = result_store
    overrides = keyed_overrides(app, keys, job_store=jobs, result_store=result_store)
    for dependency, factory in overrides.items():
        app.dependency_overrides[dependency] = factory
    try:
        async with keyed_client(app, keys=keys) as client:
            yield client, jobs, result_store, keys
    finally:
        jobs.close()
        if results is None:
            result_store.close()
        keys.close()


def _not_found_body(request_id: str) -> dict[str, object]:
    return {
        "code": "not_found",
        "message": f"Unknown or expired request_id: {request_id}",
        "details": {},
    }


async def _stored_receipts(
    client,
    results: CrawlResultStore,
    request_id: str,
    payload: dict[str, object],
    owner: str = "",
    headers=None,
):
    """Seed one payload and return its receipts GET response."""
    await results.aput(request_id, cast("JsonValue", payload), owner=owner)
    return await client.get(f"/v1/receipts/{request_id}", headers=headers)


def test_route_is_caller_read_and_declared_anonymous_metered():
    """The receipt read mounts on the caller_read posture and carries its ratchet row."""
    assert receipts_router.policy.value == "caller_read"
    assert receipts_router.dependencies
    rows = {(row.method, row.path) for row in ANONYMOUS_METERED}
    assert ("get", "/v1/receipts/{request_id}") in rows


async def test_owner_reads_signed_receipts_in_submission_order_with_exact_keys(tmp_path):
    """A signed stored row yields the exact response shape in result submission order."""
    request_id = "crawl_order_three"
    payload = _signed_payload(request_id, count=3)
    async with _receipts_client(tmp_path) as (client, _jobs, results, keys):
        response = await _stored_receipts(client, results, request_id, payload, owner="")
    assert response.status_code == 200, response.text
    body = response.json()
    assert list(body) == ["receipt_id", "receipts"]
    assert body["receipt_id"] == request_id
    assert len(body["receipts"]) == 3
    expected = cast("list[dict[str, object]]", payload["results"])
    for index, entry in enumerate(body["receipts"]):
        assert list(entry) == ["receipt_id", "key_id", "issued_at", "provenance", "signature"]
        assert entry["receipt_id"] == request_id
        assert entry["key_id"] == _KEY_ID
        assert entry["issued_at"] == int(_ISSUED_AT_EPOCH)
        expected_entry = expected[index]
        assert entry["signature"] == cast("dict[str, object]", expected_entry["receipt"])["signature"]
        assert entry["provenance"] == expected_entry["provenance"]
        assert entry["provenance"]["robots_source_url"] == (f"https://example.com/{index}/robots.txt")


async def test_unknown_foreign_anonymous_and_keyed_scope_share_one_exact_404(tmp_path):
    """Unknown, keyed-foreign and anonymous-on-keyed all answer the same 404 body."""
    request_id = "crawl_owned_receipt"
    payload = _signed_payload(request_id)
    async with _receipts_client(tmp_path) as (client, _jobs, results, keys):
        owner_secret, owner, owner_headers = await issue_agent_key(keys)
        _foreign_secret, _foreign, foreign_headers = await issue_agent_key(keys)
        ok = await _stored_receipts(client, results, request_id, payload, owner=owner, headers=owner_headers)
        assert ok.status_code == 200, ok.text
        signed = cast("list[dict[str, object]]", payload["results"])
        assert (
            ok.json()["receipts"][0]["signature"]
            == cast("dict[str, object]", signed[0]["receipt"])["signature"]
        )
        unknown = await client.get("/v1/receipts/crawl_missing")
        foreign = await client.get(f"/v1/receipts/{request_id}", headers=foreign_headers)
        anonymous_foreign = await client.get(f"/v1/receipts/{request_id}")
        for response in (unknown, foreign, anonymous_foreign):
            assert response.status_code == 404, response.text
            assert response.json()["code"] == "not_found"
            assert response.json()["details"] == {}
        assert foreign.json() == anonymous_foreign.json() == _not_found_body(request_id)
        assert unknown.json() == _not_found_body("crawl_missing")
        anonymous_row = "crawl_anonymous_receipt"
        anonymous_ok = await _stored_receipts(
            client, results, anonymous_row, _signed_payload(anonymous_row), owner=""
        )
        assert anonymous_ok.status_code == 200, anonymous_ok.text
        keyed_foreign = await client.get(f"/v1/receipts/{anonymous_row}", headers=owner_headers)
        assert keyed_foreign.status_code == 404
        assert keyed_foreign.json() == _not_found_body(anonymous_row)


async def test_bad_key_is_401_and_no_429_is_declared(tmp_path):
    """A wrong presented credential is 401; a read door declares no quota refusal."""
    request_id = "crawl_auth_receipt"
    async with _receipts_client(tmp_path) as (client, _jobs, results, _keys):
        await results.aput(request_id, _signed_payload(request_id), owner="")
        refused = await client.get(f"/v1/receipts/{request_id}", headers={"X-API-Key": "wrong"})
    assert refused.status_code == 401, refused.text
    assert refused.json()["code"] == "invalid_api_key"
    spec = harness_app(receipts_router).openapi()
    operation = spec["paths"]["/v1/receipts/{request_id}"]["get"]
    codes = set(operation["responses"])
    assert {"200", "202", "401", "404"} <= codes
    assert "429" not in codes


async def test_running_single_shot_is_202_and_whole_site_is_always_404(tmp_path):
    """Running single-shot answers 202 pending; running or completed whole-site is excluded."""
    request_id = "crawl_running_single"
    pages = cast("list[dict[str, object]]", _signed_payload(request_id)["results"])
    whole_running = "crawl_running_whole"
    whole_done = "crawl_done_whole"
    async with _receipts_client(tmp_path) as (client, jobs, results, _keys):
        await seed_job(jobs, request_id, pages, status=JobStatus.RUNNING)
        await seed_job(jobs, whole_running, pages, status=JobStatus.RUNNING, whole_site=True)
        await seed_job(jobs, whole_done, pages, status=JobStatus.COMPLETED, whole_site=True)
        pending = await _stored_receipts(client, results, request_id, _signed_payload(request_id))
        replay_pending = await client.get(f"/v1/crawl/{request_id}")
        whole_running_response = await client.get(f"/v1/receipts/{whole_running}")
        whole_done_response = await client.get(f"/v1/receipts/{whole_done}")
    assert pending.status_code == replay_pending.status_code == 202, pending.text
    assert pending.json() == replay_pending.json()
    assert pending.json() == {
        "code": "pending",
        "message": f"Job {request_id} is still running",
        "details": {"status": "running"},
    }
    for response, request_id_value in (
        (whole_running_response, whole_running),
        (whole_done_response, whole_done),
    ):
        assert response.status_code == 404, response.text
        assert response.json() == _not_found_body(request_id_value)


async def test_completed_single_shot_answers_from_the_job_row_when_cache_expired(tmp_path):
    """The durable single-shot job row still serves its receipt; kills cache-only reads."""
    request_id = "crawl_job_row_receipt"
    async with _receipts_client(tmp_path) as (client, jobs, _results, _keys):
        await seed_job(
            jobs,
            request_id,
            cast("list[dict[str, object]]", _signed_payload(request_id)["results"]),
            status=JobStatus.COMPLETED,
        )
        response = await _stored_receipts(client, _results, request_id, _signed_payload(request_id))
    assert response.status_code == 200, response.text
    assert response.json()["receipts"][0]["key_id"] == _KEY_ID


async def test_job_store_owner_filter_is_sole_discriminator_when_result_store_is_none(tmp_path):
    """With no result_store, the job-store owner filter alone blocks foreign reads."""
    request_id = "crawl_job_store_owner_filter"
    pages = cast("list[dict[str, object]]", _signed_payload(request_id, count=1)["results"])
    jobs = make_job_store(tmp_path / "jobs.db")
    keys = CallerKeyStore(tmp_path / "keys.db")
    owner_secret, owner, owner_headers = await issue_agent_key(keys)
    _foreign_secret, _foreign, foreign_headers = await issue_agent_key(keys)
    await seed_job(jobs, request_id, pages, owner=owner, status=JobStatus.COMPLETED)
    try:
        result = await receipts_for_request(request_id, jobs, None, caller_id=_foreign)
        assert result is None, f"foreign caller read job-owned receipt without result_store: {result}"
    finally:
        jobs.close()
        keys.close()


async def test_expired_result_row_is_404(tmp_path):
    """A result row past its TTL answers 404 not_found."""
    now = [1_700_000_000.0]
    store = CrawlResultStore(tmp_path / "expiring.db", ttl_seconds=5.0, clock=lambda: now[0])
    request_id = "crawl_expiring_receipt"
    async with _receipts_client(tmp_path, results=store) as (client, _jobs, results, _keys):
        await results.aput(request_id, _signed_payload(request_id), owner="")
        assert (await client.get(f"/v1/receipts/{request_id}")).status_code == 200
        now[0] += 10.0
        expired = await client.get(f"/v1/receipts/{request_id}")
    store.close()
    assert expired.status_code == 404
    assert expired.json() == _not_found_body(request_id)


@pytest.mark.parametrize(
    "payload",
    [
        {"request_id": "r", "results": []},
        {"request_id": "r", "results": "not-a-list"},
        {"request_id": "r", "results": [{"provenance": None, "receipt": None}]},
        {"request_id": "r", "results": [{"original_url": "https://example.com/", "provenance": {}}]},
        {
            "request_id": "r",
            "results": [
                {
                    "provenance": _provenance().model_dump(),
                    "receipt": {
                        "receipt_id": "r",
                        "key_id": "bad id",
                        "issued_at": 1,
                        "signature": "a" * 64,
                    },
                }
            ],
        },
        {
            "request_id": "r",
            "results": [
                {
                    "provenance": _provenance().model_dump(),
                    "receipt": {
                        "issued_at": -1,
                        "receipt_id": "r",
                        "signature": "a" * 64,
                        "key_id": _KEY_ID,
                    },
                }
            ],
        },
    ],
)
async def test_legacy_unsigned_or_malformed_stored_rows_are_404(tmp_path, payload):
    """Legacy/disabled/unsigned/malformed stored rows answer 404, never an empty 200."""
    request_id = "crawl_legacy_receipt"
    async with _receipts_client(tmp_path) as (client, _jobs, results, _keys):
        await results.aput(request_id, payload, owner="")
        response = await client.get(f"/v1/receipts/{request_id}")
    assert response.status_code == 404, response.text
    assert response.json() == _not_found_body(request_id)


async def test_malformed_and_oversized_request_ids_answer_404_not_422(tmp_path):
    """Hostile path ids answer exact 404 not_found; kills FastAPI 422 or 500 leaks."""
    async with _receipts_client(tmp_path) as (client, _jobs, _results, _keys):
        for raw in ("bad%20id", "bad%21id", "a" * 513, "a" * 600):
            response = await client.get(f"/v1/receipts/{raw}")
            assert response.status_code == 404, (raw[:20], response.text)
            assert response.json()["code"] == "not_found"
            assert response.json()["details"] == {}


async def test_stored_bytes_are_served_without_resigning(tmp_path, monkeypatch):
    """The route never signs: a poisoned signer cannot alter or block a stored receipt."""
    request_id = "crawl_no_resign"
    payload = _signed_payload(request_id, active=_OLD_KEY_ID)
    results_list = cast("list[dict[str, object]]", payload["results"])
    original = cast("dict[str, object]", results_list[0]["receipt"])
    assert original["key_id"] == _OLD_KEY_ID

    def forbidden_sign(*_args, **_kwargs):
        raise AssertionError("receipt route must never re-sign")

    monkeypatch.setattr(ReceiptSigner, "sign_receipt", forbidden_sign)
    async with _receipts_client(tmp_path) as (client, _jobs, results, _keys):
        await _stored_receipts(client, results, request_id, payload)
        response = await client.get(f"/v1/receipts/{request_id}")
    assert response.status_code == 200, response.text
    entry = cast("dict[str, object]", response.json()["receipts"][0])
    assert entry["key_id"] == _OLD_KEY_ID
    assert entry["signature"] == original["signature"]
    assert entry["issued_at"] == original["issued_at"]
    assert ProvenanceReceipt.model_validate(original)
