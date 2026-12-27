"""Signed provenance receipts: canonical bytes, tamper binding, shaping, memo, threads."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import crawlutron.config.settings as settings_module
from crawlutron.config.receipt_keyring import parse_receipt_keyring
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.provenance_receipt import ProvenanceReceipt
from crawlutron.runtime import process_state
from crawlutron.service.receipts import ReceiptKeyring, ReceiptSigner, receipt_signer_for
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    abuild_unified_crawl_response,
    build_unified_crawl_response,
    build_unified_result,
)
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from tests._result_builders import engine_result

_KEY_ID = "2026-12"
_OLD_KEY_ID = "2026-01"
_TEST_VAL_1 = "receipt-golden-secret-0123456789abcdef"
_OLD_TEST_VAL_1 = "older-receipt-secret-0123456789abcdef"
_RECEIPT_ID = "crawl_golden_receipt_0001"
_GOLDEN_CANONICAL = (
    b'{"issued_at":1700000000,"key_id":"2026-12","provenance":{'
    b'"extracted_content_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",'
    b'"raw_content_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
    b'"robots_allowed":false,"robots_evaluation":"evaluated",'
    b'"robots_source_url":"https://example.com/robots.txt","schema_version":"1",'
    b'"strategy":"HTTP_DECLARED_CRAWLER","ua_token":"crawlutron"},'
    b'"receipt_id":"crawl_golden_receipt_0001"}'
)
_GOLDEN_SIGNATURE = "6f9004c88b20eb04e1c8a523bede30c3a43d0cb823dd695f4415a8985275c8af"
_UNICODE_CANONICAL = (
    b'{"issued_at":1700000000,"key_id":"2026-12","provenance":{'
    b'"extracted_content_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",'
    b'"raw_content_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
    b'"robots_allowed":false,"robots_evaluation":"evaluated",'
    b'"robots_source_url":"https://ex\\u00e4mple.test/r\\u00f6bots.txt","schema_version":"1",'
    b'"strategy":"HTTP_DECLARED_CRAWLER","ua_token":"crawlutron"},'
    b'"receipt_id":"crawl_golden_receipt_0001"}'
)
_UNICODE_SIGNATURE = "aabd811b5732ad0efe272a2fb0684c079f38b9d63caea44fb2020de9c0f58ed8"


def _keyring(active: str = _KEY_ID, secret: str = _TEST_VAL_1) -> ReceiptKeyring:
    return parse_receipt_keyring(json.dumps({_KEY_ID: _TEST_VAL_1, _OLD_KEY_ID: _OLD_TEST_VAL_1}), active)


def _golden_provenance(source_url: str = "https://example.com/robots.txt") -> ProvenanceBlock:
    return ProvenanceBlock(
        schema_version="1",
        strategy=HTTP_DECLARED_CRAWLER,
        ua_token="crawlutron",
        robots_allowed=False,
        robots_evaluation="evaluated",
        robots_source_url=source_url,
        raw_content_sha256="a" * 64,
        extracted_content_sha256="b" * 64,
    )


def _signer(clock=lambda: 1700000000.9, active: str = _KEY_ID) -> ReceiptSigner:
    return ReceiptSigner(_keyring(active), clock=clock)


def _canonical(*, receipt_id: str, key_id: str, issued_at: int, provenance: dict[str, object]) -> bytes:
    payload = {
        "receipt_id": receipt_id,
        "key_id": key_id,
        "issued_at": issued_at,
        "provenance": provenance,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _verify(receipt: ProvenanceReceipt, provenance: dict[str, object], secret: str = _TEST_VAL_1) -> bool:
    bytes_ = _canonical(
        receipt_id=receipt.receipt_id,
        key_id=receipt.key_id,
        issued_at=receipt.issued_at,
        provenance=provenance,
    )
    expected = hmac.new(secret.encode("utf-8"), bytes_, hashlib.sha256).hexdigest()
    return hmac.compare_digest(receipt.signature, expected)


def _item():
    return engine_result(
        "https://example.com/a",
        "rendered",
        selected_strategy=HTTP_DECLARED_CRAWLER,
        html="<html>body</html>",
        markdown="# Title\nbody",
        text="body",
    )


def test_golden_canonical_payload_and_signature_are_frozen():
    """The frozen canonical bytes and HMAC-SHA256 digest for fixed key/clock/provenance."""
    signer = _signer()
    provenance = _golden_provenance()
    receipt = signer.sign_receipt(receipt_id=_RECEIPT_ID, provenance=provenance)
    assert receipt == ProvenanceReceipt(
        receipt_id=_RECEIPT_ID,
        key_id=_KEY_ID,
        issued_at=1700000000,
        signature=_GOLDEN_SIGNATURE,
    )
    canonical = _canonical(
        receipt_id=receipt.receipt_id,
        key_id=receipt.key_id,
        issued_at=receipt.issued_at,
        provenance=provenance.model_dump(mode="json"),
    )
    assert canonical == _GOLDEN_CANONICAL
    assert hmac.new(_TEST_VAL_1.encode("utf-8"), canonical, hashlib.sha256).hexdigest() == _GOLDEN_SIGNATURE
    assert _verify(receipt, provenance.model_dump(mode="json"))


def test_non_ascii_provenance_escapes_ascii_in_canonical_bytes():
    """Canonical bytes use ensure_ascii=True, so non-ASCII escapes identically everywhere."""
    provenance = _golden_provenance(source_url="https://ex\u00e4mple.test/r\u00f6bots.txt")
    receipt = _signer().sign_receipt(receipt_id=_RECEIPT_ID, provenance=provenance)
    canonical = _canonical(
        receipt_id=_RECEIPT_ID,
        key_id=_KEY_ID,
        issued_at=1700000000,
        provenance=provenance.model_dump(mode="json"),
    )
    assert canonical == _UNICODE_CANONICAL
    assert receipt.signature == _UNICODE_SIGNATURE
    assert b"\xc3\xa4" not in canonical


def test_canonical_signature_is_key_order_invariant():
    """Reordering the same claims never changes the signature; kills insertion-order dumps."""
    claims = {
        "receipt_id": _RECEIPT_ID,
        "key_id": _KEY_ID,
        "issued_at": 1700000000,
        "provenance": _golden_provenance().model_dump(mode="json"),
    }
    reordered = {
        "provenance": claims["provenance"],
        "issued_at": claims["issued_at"],
        "key_id": claims["key_id"],
        "receipt_id": claims["receipt_id"],
    }
    first = json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    second = json.dumps(reordered, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    assert first == second
    receipt = _signer().sign_receipt(receipt_id=_RECEIPT_ID, provenance=_golden_provenance())
    assert receipt.signature == hmac.new(_TEST_VAL_1.encode(), second, hashlib.sha256).hexdigest()


def test_tampering_any_signed_field_breaks_the_signature():
    """Each signed field and provenance field is bound into the HMAC; kills omissions."""
    provenance = _golden_provenance()
    base = provenance.model_dump(mode="json")
    receipt = _signer().sign_receipt(receipt_id=_RECEIPT_ID, provenance=provenance)
    assert _verify(receipt, base)
    for receipt_id, key_id, issued_at in (
        (_RECEIPT_ID + "x", _KEY_ID, 1700000000),
        (_RECEIPT_ID, "other-key", 1700000000),
        (_RECEIPT_ID, _KEY_ID, 1700000001),
    ):
        mutated = ProvenanceReceipt(
            receipt_id=receipt_id, key_id=key_id, issued_at=issued_at, signature=receipt.signature
        )
        assert not _verify(mutated, base), (receipt_id, key_id, issued_at)
    for field, changed in (
        ("schema_version", "2"),
        ("strategy", "BROWSER_HEADLESS"),
        ("ua_token", "other-agent"),
        ("robots_allowed", True),
        ("robots_evaluation", "disabled"),
        ("robots_source_url", "https://example.com/other.txt"),
        ("raw_content_sha256", "c" * 64),
        ("extracted_content_sha256", None),
    ):
        mutated_provenance = dict(base)
        mutated_provenance[field] = changed
        assert not _verify(receipt, mutated_provenance), field
    extra = dict(base)
    extra["policy_fingerprint"] = "f" * 64
    assert not _verify(receipt, extra)
    assert not _verify(
        ProvenanceReceipt(
            receipt_id=receipt.receipt_id,
            key_id=receipt.key_id,
            issued_at=receipt.issued_at,
            signature=("0" if receipt.signature[0] != "0" else "1") + receipt.signature[1:],
        ),
        base,
    )


def test_provenance_and_receipt_are_emitted_once_per_result_with_failure_arm_signed():
    """One emission computes provenance once and signs both success and failed arms."""
    signer = _signer()
    options = EnvelopeOptions(request_id=_RECEIPT_ID, receipt_signer=signer)
    response = build_unified_crawl_response([_item()], options=options)
    result = response.results[0]
    assert result.provenance is not None
    assert result.receipt is not None
    assert result.receipt.receipt_id == _RECEIPT_ID
    assert _verify(result.receipt, result.provenance.model_dump(mode="json"))
    dumped = result.model_dump()
    assert dumped["receipt"] == result.receipt.model_dump()

    def exploding(result, *, delta_context=None, chunking=None):
        del result, delta_context, chunking
        raise RuntimeError("shape failed")

    failed = build_unified_crawl_response([_item()], adapt=exploding, options=options)
    failed_result = failed.results[0]
    assert failed_result.status == CrawlStatus.failed
    assert failed_result.error == "result_shaping_failed"
    assert failed_result.provenance == ProvenanceBlock(
        schema_version="1",
        strategy=None,
        ua_token="crawlutron",
        robots_allowed=None,
        robots_evaluation=None,
        robots_source_url=None,
        raw_content_sha256=None,
        extracted_content_sha256=None,
    )
    assert failed_result.receipt is not None
    assert _verify(failed_result.receipt, failed_result.provenance.model_dump(mode="json"))


def test_disabled_signing_serializes_receipt_null_on_success_and_failure():
    """No signer leaves receipt null (never absent); kills omitting the field when disabled."""
    response = build_unified_crawl_response([_item()], options=EnvelopeOptions(request_id="r"))
    dumped = response.model_dump()["results"][0]
    assert "receipt" in dumped and dumped["receipt"] is None
    assert "provenance" in dumped and dumped["provenance"] is not None

    def boom(result, *, delta_context=None, chunking=None):
        del chunking, delta_context, result
        raise RuntimeError("shape failed")

    failed = build_unified_crawl_response([_item()], adapt=boom, options=EnvelopeOptions(request_id="r"))
    assert failed.model_dump()["results"][0]["receipt"] is None


async def test_async_signing_runs_in_the_worker_thread_off_the_event_loop():
    """Async shaping signs inside the to_thread worker; kills signing on the envelope path."""
    loop_thread = threading.get_ident()
    clock_threads: list[int] = []

    def recording_clock() -> float:
        clock_threads.append(threading.get_ident())
        return 1700000000.0

    signer = _signer(clock=recording_clock)
    response = await abuild_unified_crawl_response(
        [_item()],
        adapt=build_unified_result,
        options=EnvelopeOptions(request_id=_RECEIPT_ID, receipt_signer=signer),
    )
    assert len(clock_threads) == 1
    assert clock_threads[0] != loop_thread
    receipt = response.results[0].receipt
    assert receipt is not None and receipt.receipt_id == _RECEIPT_ID


@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_configured_signing_error_propagates_loudly(mode):
    """A broken clock (signing failure) propagates; never silently degrades to null."""

    def broken_clock() -> float:
        raise RuntimeError("clock failed")

    signer = _signer(clock=broken_clock)
    options = EnvelopeOptions(request_id=_RECEIPT_ID, receipt_signer=signer)
    with pytest.raises(RuntimeError, match="clock failed"):
        if mode == "sync":
            build_unified_crawl_response([_item()], options=options)
        else:
            await abuild_unified_crawl_response([_item()], adapt=build_unified_result, options=options)


def test_receipt_signer_for_memoizes_one_entry_and_parses_zero_per_lookup(monkeypatch):
    """Settings parse once at construction; per-request signer lookup parses zero more."""
    calls: list[tuple[str, str]] = []
    real = settings_module.parse_receipt_keyring

    def spy(keyring: str, active: str):
        calls.append((keyring, active))
        return real(keyring, active)

    monkeypatch.setattr(settings_module, "parse_receipt_keyring", spy)
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_RECEIPT_HMAC_KEYRING": json.dumps({_KEY_ID: _TEST_VAL_1}),
            "CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID": _KEY_ID,
        }
    )
    assert len(calls) == 1
    first = receipt_signer_for(settings)
    assert isinstance(first, ReceiptSigner)
    for _ in range(10):
        assert receipt_signer_for(settings) is first
        build_unified_crawl_response([_item()], options=EnvelopeOptions(request_id="r", receipt_signer=first))
    assert len(calls) == 1

    other = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_RECEIPT_HMAC_KEYRING": json.dumps({_OLD_KEY_ID: _OLD_TEST_VAL_1}),
            "CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID": _OLD_KEY_ID,
        }
    )
    second = receipt_signer_for(other)
    assert second is not None and second is not first
    assert receipt_signer_for(other) is second
    assert receipt_signer_for(settings) is not first
    assert len(calls) == 2


def test_disabled_settings_return_no_signer_and_memo_state_resets():
    """Disabled settings yield None; the one-entry memo registers with process_state."""
    process_state.reset_all_process_state(per_test_only=True)
    disabled = CrawlerSettings.from_mapping({})
    assert receipt_signer_for(disabled) is None
    assert receipt_signer_for(disabled) is None
    assert process_state.owner_has_state("crawlutron.service.receipts") is True
    process_state.reset_all_process_state(per_test_only=True)
    assert process_state.owner_has_state("crawlutron.service.receipts") is False
    enabled = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_RECEIPT_HMAC_KEYRING": json.dumps({_KEY_ID: _TEST_VAL_1}),
            "CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID": _KEY_ID,
        }
    )
    signer = receipt_signer_for(enabled)
    assert isinstance(signer, ReceiptSigner)
    assert process_state.owner_has_state("crawlutron.service.receipts") is True


def test_signer_is_lockless_and_thread_safe_across_concurrent_signs():
    """A lockless immutable signer produces independently valid receipts under threads."""
    signer = _signer(clock=lambda: 1700000000.0)
    assert not hasattr(signer, "_lock")
    assert not hasattr(signer, "lock")
    assert "_lock" not in getattr(type(signer), "__slots__", ())

    def sign(index: int) -> tuple[ProvenanceReceipt, ProvenanceBlock]:
        provenance = _golden_provenance()
        return signer.sign_receipt(receipt_id=f"crawl_concurrent_{index}", provenance=provenance), provenance

    with ThreadPoolExecutor(max_workers=8) as pool:
        produced = list(pool.map(sign, range(80)))
    assert len({receipt.receipt_id for receipt, _ in produced}) == 80
    assert {receipt.signature for receipt, _ in produced} == {
        receipt.signature
        for receipt, _ in [
            (
                signer.sign_receipt(receipt_id=f"crawl_concurrent_{index}", provenance=provenance),
                provenance,
            )
            for index, provenance in ((index, _golden_provenance()) for index in range(80))
        ]
    }
    for receipt, provenance in produced:
        assert _verify(receipt, provenance.model_dump(mode="json"))


def test_rotation_old_key_still_verifies_and_new_signs_with_active_key():
    """Changing the active key id signs new receipts with it; old receipts verify via old secret."""
    old = _signer(active=_OLD_KEY_ID)
    old_receipt = old.sign_receipt(receipt_id="crawl_old", provenance=_golden_provenance())
    assert old_receipt.key_id == _OLD_KEY_ID
    assert _verify(old_receipt, _golden_provenance().model_dump(mode="json"), secret=_OLD_TEST_VAL_1)
    new = _signer(active=_KEY_ID)
    new_receipt = new.sign_receipt(receipt_id="crawl_new", provenance=_golden_provenance())
    assert new_receipt.key_id == _KEY_ID
    assert _verify(new_receipt, _golden_provenance().model_dump(mode="json"))
    assert old_receipt.signature != new_receipt.signature
