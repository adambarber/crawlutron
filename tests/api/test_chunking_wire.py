"""F4 wire slice R5 + quiet rows: policy validation, sync/async doors, replay, render, discovery."""

from __future__ import annotations

from typing import get_args

import pytest

from crawlutron.extraction.output_formats import OutputFormat
from crawlutron.models.json_value import JsonValue
from tests._assertions import completed_crawl, submit_async_crawl, wire_result
from tests._async_harnesses import crawl_api as _crawl_api
from tests._fetcher_factories import make_crawl_payload

crawl_api = _crawl_api

CHUNK_POLICY: JsonValue = {
    "strategies": ["HTTP_DECLARED_CRAWLER"],
    "browser_profile": {"include_markdown": True},
    "chunking": {"strategy": "heading_path"},
}


def _assert_chunk_offsets(result: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    chunks = result["chunks"]
    assert isinstance(chunks, list) and chunks
    markdown = result["markdown"]
    assert isinstance(markdown, str)
    typed: list[dict[str, JsonValue]] = []
    for chunk in chunks:
        assert isinstance(chunk, dict)
        offsets = chunk["char_offsets"]
        assert isinstance(offsets, dict)
        start = offsets["start"]
        end = offsets["end"]
        text = chunk["text"]
        assert isinstance(start, int) and isinstance(end, int) and isinstance(text, str)
        assert markdown[start:end] == text
        typed.append(chunk)
    return typed


def test_r5_policy_chunking_validates_and_bad_value_maps_to_its_code():
    from crawlutron.admission.policy import ERROR_CODE_BY_FIELD, validate_wire_policy
    from crawlutron.models.crawl_policy import CrawlPolicy

    policy = CrawlPolicy.model_validate({"chunking": {"strategy": "heading_path"}})
    assert policy.chunking is not None
    assert policy.chunking.strategy == "heading_path"
    assert CrawlPolicy().chunking is None
    assert ERROR_CODE_BY_FIELD["chunking"] == "invalid_policy_chunking"
    with pytest.raises(ValueError, match="invalid_policy_chunking"):
        validate_wire_policy({"chunking": {"strategy": "semantic"}})
    with pytest.raises(ValueError, match="invalid_policy_chunking"):
        validate_wire_policy({"chunking": {"max_tokens": 100}})


def test_quiet_policy_output_is_still_refused():
    from crawlutron.admission.policy import validate_wire_policy

    with pytest.raises(ValueError) as caught:
        validate_wire_policy({"output": {"chunking": {"strategy": "heading_path"}}})
    assert str(caught.value) == "invalid_policy"


async def test_r5_sync_crawl_door_carries_chunks_and_replay_is_byte_stable(crawl_api):
    payload = make_crawl_payload(f"{crawl_api.base}/", policy=CHUNK_POLICY)
    body = await completed_crawl(crawl_api.client, payload)
    chunks = _assert_chunk_offsets(wire_result(body))
    first_replay = await crawl_api.client.get(f"/v1/crawl/{body['request_id']}")
    second_replay = await crawl_api.client.get(f"/v1/crawl/{body['request_id']}")
    assert first_replay.status_code == 200
    assert first_replay.content == second_replay.content
    assert first_replay.json()["results"][0]["chunks"] == chunks


async def test_r5_async_crawl_door_carries_chunks(crawl_api):
    payload = make_crawl_payload(f"{crawl_api.base}/", async_mode=True, policy=CHUNK_POLICY)
    _request_id, response = await submit_async_crawl(crawl_api.client, payload)
    _assert_chunk_offsets(wire_result(response.json()))


def test_quiet_no_chunking_serializes_chunks_null_and_render_path_is_none():
    from crawlutron.models.crawl_chunking_config import CrawlChunkingConfig
    from crawlutron.service.unified_shaping import build_unified_result, render_result_to_unified
    from tests._result_builders import crawl_result, engine_result

    item = engine_result("https://example.com/a", "rendered", markdown="# Title\nbody\n")
    plain = build_unified_result(item)
    assert plain.chunks is None
    assert "chunks" in plain.model_dump()
    assert plain.model_dump()["chunks"] is None

    rendered = render_result_to_unified(crawl_result("https://example.com/a"), chunking=CrawlChunkingConfig())
    assert rendered.chunks is None
    assert rendered.model_dump()["chunks"] is None


def test_quiet_output_format_chunks_is_not_a_wire_output_format():
    assert "chunks" not in get_args(OutputFormat)


def test_discovery_advertises_chunking_and_hints_reconcile_chonkie():
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.models.crawl_policy import CrawlPolicy
    from crawlutron_rest.discovery.agent_hints import EXAMPLE_POLICIES, agent_hints_payload
    from crawlutron_rest.discovery.capabilities import OUTPUT_FIELDS, capabilities_payload

    capabilities = capabilities_payload(CrawlerSettings.from_mapping())
    assert "chunks" in OUTPUT_FIELDS
    assert capabilities["features"]["chunking"] is True

    hints = agent_hints_payload()
    guidance = " ".join(hints["guidance"]).lower()
    assert "chunk_id" in guidance
    assert "policy.chunking" in guidance
    assert "chonkie" in guidance
    chunked = EXAMPLE_POLICIES["rag_chunked"]
    assert CrawlPolicy.model_validate(chunked).chunking is not None
