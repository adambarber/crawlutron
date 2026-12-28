"""Signed receipt models and the additive per-result receipt field."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.provenance_receipt import ProvenanceReceipt
from crawlutron.models.receipt_entry import ReceiptEntry
from crawlutron.models.receipt_response import ReceiptResponse
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.storage.migrations import StoreSchema
from crawlutron_rest.discovery.capabilities import OUTPUT_FIELDS, capabilities_payload

_SIGNATURE = "6f9004c88b20eb04e1c8a523bede30c3a43d0cb823dd695f4415a8985275c8af"
_RECEIPT_ID = "crawl_golden_receipt_0001"

_RESULT_FIELDS = [
    "original_url",
    "normalized_url",
    "final_url",
    "status",
    "classification",
    "selected_strategy",
    "attempted_strategies",
    "error",
    "markdown",
    "metadata",
    "html",
    "text",
    "quality_score",
    "classification_evidence",
    "http_status",
    "headers",
    "content_type",
    "extraction_method",
    "diagnostics",
    "discovered_link_count",
    "discovered_links_truncated",
    "discovered_links",
    "next_page_url",
    "validators",
    "delta_classification",
    "delta_evidence",
    "chunks",
    "chunks_truncated",
    "chunks_next_offset",
    "provenance",
    "receipt",
    "contracts",
]


def _provenance() -> ProvenanceBlock:
    return ProvenanceBlock(
        schema_version="1",
        strategy="HTTP_DECLARED_CRAWLER",
        ua_token="crawlutron",
        robots_allowed=False,
        robots_evaluation="evaluated",
        robots_source_url="https://example.com/robots.txt",
        raw_content_sha256="a" * 64,
        extracted_content_sha256="b" * 64,
    )


def _receipt(**overrides: object) -> ProvenanceReceipt:
    values: dict[str, object] = {
        "receipt_id": _RECEIPT_ID,
        "key_id": "2026-12",
        "issued_at": 1700000000,
        "signature": _SIGNATURE,
    }
    values.update(overrides)
    return ProvenanceReceipt.model_validate(values)


def test_provenance_receipt_field_set_and_order_are_exact():
    """Receipt claims are exactly id, key id, issued_at and signature; kills extra/missing claims."""
    assert list(ProvenanceReceipt.model_fields) == ["receipt_id", "key_id", "issued_at", "signature"]
    assert "provenance" not in ProvenanceReceipt.model_fields
    assert "schema_version" not in ProvenanceReceipt.model_fields


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("issued_at", -1),
        ("issued_at", True),
        ("key_id", ""),
        ("key_id", "a" * 65),
        ("key_id", "bad space"),
        ("key_id", "bad/slash"),
        ("signature", ""),
        ("signature", "A" * 64),
        ("signature", "g" * 64),
        ("signature", "a" * 63),
        ("signature", "a" * 65),
    ],
)
def test_provenance_receipt_refuses_malformed_claims(field, value):
    """Malformed ids, signatures and negative timestamps refuse at the model edge."""
    with pytest.raises(ValidationError):
        _receipt(**{field: value})


def test_provenance_receipt_accepts_boundary_values():
    """Boundary id lengths and lowercase hex signatures are admitted."""
    one = _receipt(key_id="a")
    assert one.key_id == "a"
    long_id = _receipt(key_id="Z" * 64)
    assert long_id.key_id == "Z" * 64
    zero = _receipt(issued_at=0)
    assert zero.issued_at == 0


def test_receipt_entry_and_response_exact_keys_and_order():
    """Response shape is {receipt_id, receipts:[{receipt_id,key_id,issued_at,provenance,signature}]}."""
    entry = ReceiptEntry(
        receipt_id=_RECEIPT_ID,
        key_id="2026-12",
        issued_at=1700000000,
        provenance=_provenance(),
        signature=_SIGNATURE,
    )
    response = ReceiptResponse(receipt_id=_RECEIPT_ID, receipts=[entry])
    dumped = response.model_dump()
    assert list(dumped) == ["receipt_id", "receipts"]
    assert dumped["receipt_id"] == _RECEIPT_ID
    assert list(dumped["receipts"][0]) == [
        "receipt_id",
        "key_id",
        "issued_at",
        "provenance",
        "signature",
    ]
    assert dumped["receipts"][0]["signature"] == _SIGNATURE
    assert dumped["receipts"][0]["provenance"] == _provenance().model_dump()


def test_unified_result_field_order_places_receipt_adjacent_to_provenance():
    """The new field is additive and adjacent: provenance then receipt, no earlier field moved."""
    assert list(UnifiedCrawlResult.model_fields) == _RESULT_FIELDS
    assert list(UnifiedCrawlResult.model_fields).index("receipt") == (
        list(UnifiedCrawlResult.model_fields).index("provenance") + 1
    )


def test_old_stored_payload_revalidates_with_null_receipt_and_no_extra_fields():
    """Old envelopes without receipt validate to null; kills a required field."""
    old_payload = {
        "results": [
            {
                "classification": "rendered",
                "original_url": "https://example.com/",
                "status": "success",
            }
        ],
        "request_id": "r-legacy",
        "submitted_count": 1,
        "success": True,
        "policy_schema_version": "2026-06-23",
    }
    response = UnifiedCrawlResponse.model_validate(old_payload)
    result = response.results[0]
    assert result.provenance is None
    assert result.receipt is None
    dumped = response.model_dump()["results"][0]
    assert dumped["receipt"] is None
    assert dumped["provenance"] is None


def test_disabled_result_gains_only_the_additive_receipt_key():
    """A new disabled shaped result adds exactly receipt: null and nothing else."""
    result = UnifiedCrawlResult(
        original_url="https://example.com/",
        status="success",
        classification="rendered",
    )
    dumped = result.model_dump()
    assert list(dumped) == _RESULT_FIELDS
    assert dumped["receipt"] is None
    without_receipt = set(_RESULT_FIELDS) - {"receipt"}
    assert set(dumped) - {"receipt"} == without_receipt


def test_capabilities_advertises_receipt_output_field_without_a_feature_flag():
    """Capabilities names receipt truthfully and keeps features.receipts absent."""
    payload = capabilities_payload(CrawlerSettings.from_mapping())
    assert "receipt" in OUTPUT_FIELDS
    assert OUTPUT_FIELDS.count("receipt") == 1
    assert OUTPUT_FIELDS.index("receipt") == OUTPUT_FIELDS.index("provenance") + 1
    assert payload["output_fields"] == OUTPUT_FIELDS
    assert "receipts" not in payload["features"]
    assert payload["features"]["provenance"] is True


def test_sdk_crawl_response_tolerates_receipt_on_results():
    """The SDK keeps results as tolerant dicts carrying a signed receipt unchanged."""
    from crawlutron_sdk.models import CrawlResponse

    receipt = {
        "receipt_id": _RECEIPT_ID,
        "key_id": "2026-12",
        "issued_at": 1700000000,
        "signature": _SIGNATURE,
    }
    response = CrawlResponse.model_validate(
        {
            "request_id": _RECEIPT_ID,
            "submitted_count": 1,
            "policy_schema_version": "v",
            "success": True,
            "results": [{"original_url": "https://example.com/", "receipt": receipt, "provenance": {}}],
        }
    )
    assert response.results[0]["receipt"] == receipt


def test_no_receipt_store_table_or_migration_is_added():
    """Receipts ride the existing result row; kills adding a dedicated receipt table."""
    assert not any("receipt" in schema.value for schema in StoreSchema)
    assert {schema.value for schema in StoreSchema} == {
        "crawl_jobs",
        "results",
        "coordination_counters",
        "coordination_cookies",
        "coordination_throttle_buckets",
        "coordination_sync_slots",
        "watches",
        "caller_keys",
        "crawl_spills",
        "key_admin_events",
        "archives",
    }
