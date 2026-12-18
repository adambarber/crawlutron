"""Payload-cap boundary and end-to-end rows for the declared result contract."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import cast

import pytest

import crawlutron.models.crawl_result as crawl_result
from crawlutron.admission.policy import read_policy
from crawlutron.models.crawl_policy_vocabulary import MAX_HEADERS_PER_REQUEST
from crawlutron.models.crawl_task import CrawlTask
from crawlutron.models.page_metadata import PageMetadata
from crawlutron.models.policy_manifest import PolicyDecisionLog
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.models.serialization import to_dict
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.orchestration.admission_stall import spill_payload_cap
from crawlutron.orchestration.pipeline_spill import SpillState, report_undispatched
from crawlutron.safety.json_safe import dump_json
from crawlutron.service.response_shaping import EnvelopeOptions, abuild_unified_crawl_response
from crawlutron.service.unified_shaping import build_unified_result
from crawlutron.storage.result_store import CrawlSpillStore
from crawlutron.vocabulary.limits import MAX_DISCOVERED_LINKS, MAX_HEADER_VALUE_BYTES
from crawlutron_admit import IdleReason
from tests._crawl_runners import crawled_results
from tests._policy_factories import canonical
from tests._result_builders import engine_result

ROOT = "http://example.com/"


def _stripped_policy(max_discovered_links: int = 0):
    return read_policy(
        {
            "limits": {"max_content_length_bytes": 1, "max_discovered_links": max_discovered_links},
            "browser_profile": {"include_html": False, "include_text": False},
        }
    )


def _boundary_metadata(fill: str) -> PageMetadata:
    metadata = cast(
        "PageMetadata",
        {key: fill * MAX_HEADER_VALUE_BYTES for key in PageMetadata.__annotations__ if key != "json_ld"},
    )
    metadata["json_ld"] = {"@type": "Thing"}
    return metadata


def _boundary_result(fill: str) -> crawl_result.EngineCrawlResult:
    headers = {f"x-h-{i}": fill * MAX_HEADER_VALUE_BYTES for i in range(MAX_HEADERS_PER_REQUEST)}
    result = engine_result(
        "https://example.test/page",
        "rendered",
        headers=headers,
        validators={"etag": fill * MAX_HEADER_VALUE_BYTES, "last_modified": fill * MAX_HEADER_VALUE_BYTES},
        llm_metadata=_boundary_metadata(fill),
    )
    evidence = {
        "classification": "rendered",
        "signature": "x",
        "source": "visible_text",
        "context": fill * 200,
    }
    return replace(result, classification_evidence=(evidence,))


def test_spill_cap_covers_escaped_metadata_at_declared_bounds():
    """Escaped metadata at declared bounds fits only with shared JSON escape headroom."""
    cap = spill_payload_cap(_stripped_policy(), global_concurrency=1)
    blob = dump_json({"i": 0, "r": to_dict(_boundary_result("é"))})
    assert len(blob) > MAX_HEADERS_PER_REQUEST * MAX_HEADER_VALUE_BYTES
    assert len(blob) <= cap


def test_spill_cap_covers_astral_code_points_at_declared_bounds():
    """An astral code point escapes to a 12-char surrogate pair; the cap must cover it."""
    astral = "\U0001f600"
    blob = dump_json({"i": 0, "r": to_dict(_boundary_result(astral))})
    assert len(dump_json(astral)) == 14, "an astral code point escapes to 12 chars plus quotes"
    assert len(blob) <= spill_payload_cap(_stripped_policy(), global_concurrency=1)


def test_spill_cap_covers_max_discovered_links_serialized_shape():
    """The discovered-link metadata term covers the declared serialized shape."""
    count = 400
    links = [f"http://example.test/{'a' * 8000}-{i}" for i in range(count)]
    result = engine_result("http://example.test/", "rendered", links=links)
    blob = dump_json({"i": 0, "r": to_dict(result)})
    assert len(blob) <= spill_payload_cap(_stripped_policy(count), global_concurrency=1)


@pytest.mark.parametrize("link_count", [30, MAX_DISCOVERED_LINKS], ids=["30-links", "max-links"])
async def test_rendered_page_without_html_spills_all_discovered_links(tmp_path, link_count):
    """Rendered include_html:false pages keep every declared discovered link."""
    anchors = "".join(
        f'<a href="/page-{i}?q={"x" * 60}">anchor text {i} with words</a>' for i in range(link_count)
    )
    pages = {"/": (200, f"<html><body>{anchors}</body></html>", "text/html")}
    spill = CrawlSpillStore(tmp_path / f"links-{link_count}.db")
    try:
        out = await crawled_results(
            pages,
            limits={"max_depth": 1, "max_pages": 1, "max_discovered_links": link_count},
            policy={"browser_profile": {"include_html": False, "include_text": False}},
            spill_store=spill,
        )
    finally:
        spill.close()
    assert "delivery_failures" not in out
    assert len(out["results"]) == 1
    result = out["results"][0]
    assert result.classification == "rendered"
    assert len(result.discovered_links) == link_count


class _FailingFirstSpill(CrawlSpillStore):
    def put(self, request_id, sequence, result, *, max_payload_bytes=None):
        if sequence == 0:
            raise OSError("spill sink full")
        return super().put(request_id, sequence, result, max_payload_bytes=max_payload_bytes)


async def test_recursive_depth_one_spill_sink_failure_records_delivery_failure(tmp_path):
    """A dispatched-batch recursive spill failure is named, never raised (not the stall path)."""
    store = _FailingFirstSpill(tmp_path / "recursive-sink.db")
    pages = {
        "/": (200, '<html><a href="/child">child</a></html>', "text/html"),
        "/child": (200, "<html>child</html>", "text/html"),
    }
    try:
        out = await crawled_results(pages, limits={"max_depth": 1, "max_pages": 2}, spill_store=store)
    finally:
        store.close()
    assert out["delivery_failures"] == [0]
    [child] = out["results"]
    assert child.normalized_url is not None
    assert child.normalized_url.raw == "http://example.com/child"
    options = EnvelopeOptions(
        delivery_failures=out["delivery_failures"],
        policy_schema_version=out["policy_schema_version"],
        request_id=out["request_id"],
        submitted_count=out["submitted_count"],
    )
    response = await abuild_unified_crawl_response(
        out["results"], options=options, adapt=build_unified_result
    )
    assert response.success is False
    assert response.delivery_failures == [0]


class _FailingAllSpill(CrawlSpillStore):
    def put(self, request_id, sequence, result, *, max_payload_bytes=None):
        raise OSError("spill sink full")


async def test_report_undispatched_sink_failure_is_recorded_and_decision_logged(tmp_path):
    """report_undispatched records a failed pre-dispatch write as a delivery failure."""
    job = CrawlTask(
        index=0,
        original_url="http://example.test/stuck",
        normalized_url=canonical("http://example.test/stuck"),
    )
    store = _FailingAllSpill(tmp_path / "report.db")
    state = cast(
        "SpillState",
        SimpleNamespace(
            spill=store,
            request_id="report-failure",
            include_html=True,
            include_text=True,
            spill_max_payload_bytes=None,
            delivery_failures=[],
            decisions=PolicyDecisionLog(),
        ),
    )
    try:
        await report_undispatched(state, [job], IdleReason.OVERSIZE)
        assert state.delivery_failures == [0]
        [decision] = state.decisions.manifest().decisions
        assert decision.classification == "admission_stalled"
    finally:
        store.close()


def test_direct_response_envelope_forces_failure_on_delivery_failures():
    """The model validator refuses success beside delivery failures."""
    response = UnifiedCrawlResponse(
        request_id="r",
        submitted_count=1,
        policy_schema_version="v",
        success=True,
        results=[],
        delivery_failures=[0],
    )
    assert response.success is False


def test_producer_envelope_delivery_failures_are_typed():
    envelope: ProducerEnvelope = {
        "request_id": "r",
        "submitted_count": 1,
        "policy_schema_version": "v",
        "results": [],
        "delivery_failures": [0],
    }
    assert envelope["delivery_failures"] == [0]
