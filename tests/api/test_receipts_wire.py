"""Receipt persistence across crawl/async/MCP/render paths, offline verify, no re-signing."""

from __future__ import annotations

import json
import sqlite3
from typing import cast

from crawlutron.config.receipt_keyring import parse_receipt_keyring
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.provenance_receipt import ProvenanceReceipt
from crawlutron.service.receipts import ReceiptSigner
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    abuild_unified_crawl_response,
    build_unified_crawl_response,
    build_unified_result,
)
from crawlutron.storage.result_store import CrawlResultStore
from tests._app_factory import serve_fresh_app
from tests._crawl_runners import make_crawl_payload
from tests._job_harnesses import post_render_with_pool
from tests._policy_factories import job_store as make_job_store
from tests._result_builders import engine_result

_KEY_ID = "2026-12"
_OLD_KEY_ID = "2026-01"
_TEST_VAL_1 = "wire-receipt-secret-0123456789abcdef"
_OLD_TEST_VAL_1 = "wire-old-secret-0123456789abcdefgh"
_FIXED = 1700000000.75
_KEYRING_JSON = json.dumps({_KEY_ID: _TEST_VAL_1, _OLD_KEY_ID: _OLD_TEST_VAL_1})


def _settings(active: str = _KEY_ID, extra: dict[str, str] | None = None) -> CrawlerSettings:
    mapping = {
        "CRAWLUTRON_RECEIPT_HMAC_KEYRING": _KEYRING_JSON,
        "CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID": active,
    }
    if extra:
        mapping.update(extra)
    return CrawlerSettings.from_mapping(mapping)


def _signer(active: str = _KEY_ID) -> ReceiptSigner:
    keyring = parse_receipt_keyring(_KEYRING_JSON, active)
    return ReceiptSigner(keyring, clock=lambda: _FIXED)


def _offline_verify(
    receipt: dict[str, object],
    provenance: dict[str, object],
    secret: str = _TEST_VAL_1,
) -> bool:
    import hashlib
    import hmac

    canonical = json.dumps(
        {
            "receipt_id": receipt["receipt_id"],
            "key_id": receipt["key_id"],
            "issued_at": receipt["issued_at"],
            "provenance": provenance,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    return hmac.compare_digest(str(receipt["signature"]), expected)


def _item():
    return engine_result(
        "https://example.com/a",
        "rendered",
        html="<html>body</html>",
        markdown="# Title\nbody",
        text="body",
    )


async def test_sync_crawl_embeds_and_serves_signed_receipts_without_reseeding(
    async_client, base_url, override_settings
):
    """The real /v1/crawl -> /v1/receipts -> /v1/crawl replay chain serves one signed receipt."""
    override_settings(RECEIPT_HMAC_KEYRING=_KEYRING_JSON, RECEIPT_ACTIVE_KEY_ID=_KEY_ID)
    crawled = await async_client.post("/v1/crawl", json=make_crawl_payload(base_url))
    assert crawled.status_code == 200, crawled.text
    body = crawled.json()
    request_id = body["request_id"]
    row = body["results"][0]
    assert row["provenance"] is not None
    assert row["receipt"] is not None
    receipt = row["receipt"]
    assert receipt["receipt_id"] == request_id
    assert receipt["key_id"] == _KEY_ID
    assert isinstance(receipt["issued_at"], int) and receipt["issued_at"] >= 0
    assert _offline_verify(receipt, row["provenance"])
    assert _TEST_VAL_1 not in crawled.text and _OLD_TEST_VAL_1 not in crawled.text

    fetched = await async_client.get(f"/v1/receipts/{request_id}")
    assert fetched.status_code == 200, fetched.text
    receipt_body = fetched.json()
    assert receipt_body["receipt_id"] == request_id
    assert receipt_body["receipts"] == [
        {
            "receipt_id": request_id,
            "key_id": receipt["key_id"],
            "issued_at": receipt["issued_at"],
            "provenance": row["provenance"],
            "signature": receipt["signature"],
        }
    ]
    assert _offline_verify(receipt_body["receipts"][0], receipt_body["receipts"][0]["provenance"])

    replay = await async_client.get(f"/v1/crawl/{request_id}")
    assert replay.status_code == 200
    replay_body = replay.json()
    assert replay_body["results"][0]["receipt"] == receipt
    assert replay.content == (await async_client.get(f"/v1/crawl/{request_id}")).content

    override_settings(RECEIPT_HMAC_KEYRING=_KEYRING_JSON, RECEIPT_ACTIVE_KEY_ID=_OLD_KEY_ID)
    rotated = await async_client.get(f"/v1/receipts/{request_id}")
    assert rotated.status_code == 200
    assert rotated.json()["receipts"][0] == receipt_body["receipts"][0]
    assert rotated.json()["receipts"][0]["key_id"] == _KEY_ID


async def test_disabled_crawl_serializes_receipt_null_and_receipt_route_404s(
    async_client, base_url, override_settings
):
    """With signing disabled a crawl still carries receipt: null and GET receipts is 404."""
    override_settings(RECEIPT_HMAC_KEYRING="", RECEIPT_ACTIVE_KEY_ID="")
    crawled_null = await async_client.post("/v1/crawl", json=make_crawl_payload(base_url))
    assert crawled_null.status_code == 200, crawled_null.text
    body = crawled_null.json()
    row = body["results"][0]
    assert "receipt" in row and row["receipt"] is None
    assert row["provenance"] is not None
    response = await async_client.get(f"/v1/receipts/{body['request_id']}")
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "not_found"


async def test_async_single_shot_round_trip_keeps_the_same_receipt(async_client, base_url, override_settings):
    """The async runner stores its signed row; polling reads the exact stored receipt."""
    override_settings(RECEIPT_HMAC_KEYRING=_KEYRING_JSON, RECEIPT_ACTIVE_KEY_ID=_KEY_ID)
    accepted = await async_client.post("/v1/crawl", json=make_crawl_payload(base_url, async_mode=True))
    assert accepted.status_code == 202, accepted.text
    request_id = accepted.json()["request_id"]
    from tests._assertions import poll_crawl_completion

    completed = await poll_crawl_completion(async_client, request_id, timeout=15.0, interval=0.1)
    completed_body = completed.json()
    row = completed_body["results"][0]
    assert row["receipt"] is not None
    assert row["receipt"]["receipt_id"] == request_id
    assert _offline_verify(row["receipt"], row["provenance"])
    fetched = await async_client.get(f"/v1/receipts/{request_id}")
    assert fetched.status_code == 200, fetched.text
    entry = fetched.json()["receipts"][0]
    assert entry["signature"] == row["receipt"]["signature"]
    assert entry["key_id"] == _KEY_ID
    assert entry["issued_at"] == row["receipt"]["issued_at"]


async def test_mcp_crawl_carries_signed_receipt_and_extract_drops_it(tmp_path, base_url):
    """Shared shaping gives MCP crawl the signed receipt; crawl_and_extract has no receipt."""
    from crawlutron.models.crawl_request import CrawlRequest
    from crawlutron_mcp.handlers import dispatch as tool_dispatch
    from crawlutron_mcp.registry import TOOLS_BY_NAME

    job_store = make_job_store(tmp_path / "jobs.db")
    result_store = CrawlResultStore(tmp_path / "results.db")
    try:
        settings = _settings(
            extra={"CRAWLUTRON_ALLOW_PRIVATE_TARGETS": "1", "CRAWLUTRON_CACHE_DIR": str(tmp_path)}
        )
        payload = CrawlRequest.model_validate(make_crawl_payload(base_url))
        crawl = await tool_dispatch(
            TOOLS_BY_NAME["crawl"],
            payload,
            settings=settings,
            shutdown_event=None,
            job_store=job_store,
            result_store=result_store,
        )
        extract = await tool_dispatch(
            TOOLS_BY_NAME["crawl_and_extract"],
            payload,
            settings=settings,
            shutdown_event=None,
            job_store=job_store,
            result_store=result_store,
        )
    finally:
        job_store.close()
        result_store.close()
    assert crawl.is_error is False
    structured = cast("dict[str, object]", crawl.structured)
    results = cast("list[dict[str, object]]", structured["results"])
    row = results[0]
    assert row["receipt"] is not None
    assert _offline_verify(
        cast("dict[str, object]", row["receipt"]), cast("dict[str, object]", row["provenance"])
    )
    assert cast("dict[str, object]", row["receipt"])["receipt_id"] == structured["request_id"]
    assert extract.is_error is False
    extract_structured = cast("dict[str, object]", extract.structured)
    page = cast("list[dict[str, object]]", extract_structured["pages"])[0]
    assert "receipt" not in page and "provenance" not in page
    assert not hasattr(extract.structured, "receipt")
    assert "receipt" not in TOOLS_BY_NAME and "get_receipt" not in TOOLS_BY_NAME


async def test_render_response_is_signed_inline_and_never_stored_for_receipt_read(
    async_client, override_settings, monkeypatch
):
    """Render shapes through the same seam; its inline receipt has no stored row (404)."""
    import crawlutron.service.render_endpoint as render_endpoint

    override_settings(RECEIPT_HMAC_KEYRING=_KEYRING_JSON, RECEIPT_ACTIVE_KEY_ID=_KEY_ID)

    class _Worker:
        def __init__(self, pool):
            del pool

        async def __call__(self, job):
            return engine_result("http://example.com/", "rendered", markdown="# Title\nbody")

    monkeypatch.setattr(render_endpoint, "PooledBrowserWorker", _Worker)
    response = await post_render_with_pool(async_client, object(), "http://example.com/")
    assert response.status_code == 200, response.text
    body = response.json()
    render_id = body["request_id"]
    row = body["results"][0]
    assert row["receipt"] is not None
    assert row["receipt"]["receipt_id"] == render_id
    assert _offline_verify(row["receipt"], row["provenance"])
    fetched = await async_client.get(f"/v1/receipts/{render_id}")
    assert fetched.status_code == 404
    assert fetched.json()["code"] == "not_found"


async def test_openapi_capabilities_and_wire_never_carry_the_keyring_secret(tmp_path, base_url):
    """OpenAPI, capabilities, crawl wire and receipt responses never expose keyring secrets."""
    settings = _settings(
        extra={"CRAWLUTRON_CACHE_DIR": str(tmp_path), "CRAWLUTRON_LOG_FILE": str(tmp_path / "log.jsonl")}
    )
    async with serve_fresh_app(settings) as (app, client):
        import asyncio

        app.state.shutdown_event = asyncio.Event()
        openapi = await client.get("/openapi.json")
        capabilities = await client.get("/v1/capabilities")
        crawled = await client.post("/v1/crawl", json=make_crawl_payload(base_url))
        assert crawled.status_code == 200, crawled.text
        request_id = crawled.json()["request_id"]
        receipts = await client.get(f"/v1/receipts/{request_id}")
        assert receipts.status_code == 200, receipts.text
        assert "receipt" in capabilities.json()["output_fields"]
        db_path = app.state.job_store.db_path
        connection = sqlite3.connect(db_path)
        try:
            tables = {
                row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        finally:
            connection.close()
    assert not any("receipt" in name for name in tables)
    for response in (openapi, capabilities, crawled, receipts):
        assert _TEST_VAL_1 not in response.text
        assert _OLD_TEST_VAL_1 not in response.text
    spec = openapi.json()
    assert "receipt_id" in spec["components"]["schemas"]["ReceiptResponse"]["properties"]


async def test_keyring_parses_once_at_composition_and_zero_across_requests(tmp_path, base_url, monkeypatch):
    """Composition parses the keyring once; crawl and receipt requests re-parse zero times."""
    import crawlutron.config.settings as settings_module

    calls: list[int] = []
    real = settings_module.parse_receipt_keyring

    def spy(keyring: str, active: str):
        if keyring == _KEYRING_JSON and active == _KEY_ID:
            calls.append(1)
        return real(keyring, active)

    monkeypatch.setattr(settings_module, "parse_receipt_keyring", spy)
    settings = _settings(
        extra={"CRAWLUTRON_CACHE_DIR": str(tmp_path), "CRAWLUTRON_LOG_FILE": str(tmp_path / "log.jsonl")}
    )
    assert len(calls) == 1
    async with serve_fresh_app(settings) as (app, client):
        import asyncio

        app.state.shutdown_event = asyncio.Event()
        for _ in range(2):
            posted = await client.post("/v1/crawl", json=make_crawl_payload(base_url))
            assert posted.status_code == 200, posted.text
            request_id = posted.json()["request_id"]
            assert (await client.get(f"/v1/receipts/{request_id}")).status_code == 200
    assert len(calls) == 1


def test_shaping_helper_disabled_vs_enabled_keeps_exact_additive_key():
    """Builder path: disabled is receipt null, enabled is signed; no other key changes."""
    disabled = build_unified_crawl_response([_item()], options=EnvelopeOptions(request_id="r1")).model_dump()
    enabled = build_unified_crawl_response(
        [_item()], options=EnvelopeOptions(request_id="r1", receipt_signer=_signer())
    ).model_dump()
    disabled_row = disabled["results"][0]
    enabled_row = enabled["results"][0]
    assert set(disabled_row) == set(enabled_row)
    assert disabled_row["receipt"] is None
    assert enabled_row["receipt"] is not None
    assert enabled_row["receipt"]["receipt_id"] == "r1"
    assert _offline_verify(enabled_row["receipt"], enabled_row["provenance"])
    assert (
        ProvenanceReceipt.model_validate(enabled_row["receipt"]).signature
        == enabled_row["receipt"]["signature"]
    )


async def test_async_shaping_signing_uses_worker_thread_and_request_id():
    """Async builder binds the envelope request_id into the receipt off the loop."""
    response = await abuild_unified_crawl_response(
        [_item()],
        adapt=build_unified_result,
        options=EnvelopeOptions(request_id="req_async_builder", receipt_signer=_signer()),
    )
    row = response.results[0]
    receipt = row.receipt
    provenance = row.provenance
    assert receipt is not None and receipt.receipt_id == "req_async_builder"
    assert _offline_verify(receipt.model_dump(), cast("ProvenanceBlock", provenance).model_dump())


def test_signed_row_provenance_type_matches_model():
    """The provenance carried by a receipt route entry validates as ProvenanceBlock."""
    response = build_unified_crawl_response(
        [_item()], options=EnvelopeOptions(request_id="r", receipt_signer=_signer())
    )
    provenance = ProvenanceBlock.model_validate(response.model_dump()["results"][0]["provenance"])
    assert provenance.schema_version == "1"
