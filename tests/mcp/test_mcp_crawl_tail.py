"""MCP crawl tail: completion metric + result-store put, shared with REST."""

from __future__ import annotations

import pytest

from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.map_request import MapRequest
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.runtime.metrics import get_metrics
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron_mcp.handlers import dispatch as tool_dispatch
from crawlutron_mcp.registry import TOOLS_BY_NAME
from tests._result_builders import engine_result

CHUNK_MARKDOWN = "# Title\nintro\n\n## Details\nmore\n"


@pytest.fixture
def result_store(tmp_path):
    """ResultStore backed by a per-test SQLite db under ``tmp_path``."""
    from crawlutron.storage.safe_db import allow_on_loop

    store = CrawlResultStore(tmp_path / "results.db")
    with allow_on_loop():
        yield store
    store.close()


async def _mcp_crawl(
    job_store,
    result_store,
    monkeypatch,
    *,
    policy: dict[str, object] | None = None,
    results: list[EngineCrawlResult] | None = None,
):
    """Run one MCP crawl with the engine stubbed; return the ToolResult."""
    scripted = results or []
    envelope: ProducerEnvelope = {
        "request_id": "req_mcp_tail",
        "results": scripted,
        "submitted_count": len(scripted),
        "policy_schema_version": "",
    }

    async def _fake_execute(*args, **kwargs):
        return envelope

    monkeypatch.setattr("crawlutron_mcp.handlers.execute_crawl", _fake_execute)
    request: dict[str, object] = {"url": "http://example.com/"}
    if policy is not None:
        request["policy"] = policy
    payload = CrawlRequest.model_validate(request)
    return await tool_dispatch(
        TOOLS_BY_NAME["crawl"],
        payload,
        settings=None,
        shutdown_event=None,
        job_store=job_store,
        result_store=result_store,
    )


def _only_result_row(result):
    """The single result row of a successful MCP crawl, with its envelope checked."""
    assert result.is_error is False
    assert isinstance(result.structured, dict)
    rows = result.structured["results"]
    assert isinstance(rows, list)
    assert len(rows) == 1
    row = rows[0]
    assert isinstance(row, dict)
    return row


async def test_mcp_crawl_leaves_a_replayable_result_store_row(job_store, result_store, monkeypatch):
    """An MCP crawl must persist its response so the replay door serves it by request_id."""
    result = await _mcp_crawl(job_store, result_store, monkeypatch)
    assert result.is_error is False
    assert await result_store.aget("req_mcp_tail") is not None


async def test_mcp_crawl_emits_the_completion_metric(job_store, result_store, monkeypatch):
    """An MCP crawl must move crawl_requests_total like the REST door does."""
    before = (await get_metrics().snapshot()).crawl_requests_total
    await _mcp_crawl(job_store, result_store, monkeypatch)
    after = (await get_metrics().snapshot()).crawl_requests_total
    assert after == before + 1


async def test_mcp_crawl_threads_policy_chunking_into_the_shared_tail(job_store, result_store, monkeypatch):
    """An MCP crawl requesting policy.chunking must return chunks, not silently drop them."""
    result = await _mcp_crawl(
        job_store,
        result_store,
        monkeypatch,
        policy={"chunking": {"strategy": "heading_path"}},
        results=[engine_result("http://example.com/", "rendered", markdown=CHUNK_MARKDOWN)],
    )
    row = _only_result_row(result)
    chunks = row["chunks"]
    assert isinstance(chunks, list) and len(chunks) == 2
    paths = []
    for chunk in chunks:
        assert isinstance(chunk, dict)
        paths.append(chunk["heading_path"])
    assert paths == [["Title"], ["Title", "Details"]]
    assert row["chunks_truncated"] is False
    assert row["chunks_next_offset"] is None


async def test_mcp_crawl_carries_the_same_provenance_block_as_the_shared_tail(
    job_store, result_store, monkeypatch
):
    """MCP crawl rows include the shared envelope's provenance; kills an MCP-only drop."""
    result = await _mcp_crawl(
        job_store,
        result_store,
        monkeypatch,
        results=[engine_result("http://example.com/", "rendered", markdown="# Title\nbody\n")],
    )
    row = _only_result_row(result)
    provenance = row["provenance"]
    assert isinstance(provenance, dict)
    assert provenance["schema_version"] == "1"
    assert provenance["ua_token"] == "crawlutron"
    assert provenance["extracted_content_sha256"] is not None


async def test_mcp_crawl_without_policy_chunking_leaves_chunk_tail_null(job_store, result_store, monkeypatch):
    """Default MCP crawl serializes the chunk tail as null, matching every other door."""
    result = await _mcp_crawl(
        job_store,
        result_store,
        monkeypatch,
        results=[engine_result("http://example.com/", "rendered", markdown=CHUNK_MARKDOWN)],
    )
    row = _only_result_row(result)
    assert row["chunks"] is None
    assert row["chunks_truncated"] is None
    assert row["chunks_next_offset"] is None


async def test_mcp_map_refuses_policy_chunking_with_named_error(job_store):
    """MCP map agrees with REST: policy.chunking is refused with its named code."""
    payload = MapRequest.model_validate(
        {"url": "http://example.com/", "policy": {"chunking": {"strategy": "heading_path"}}}
    )
    result = await tool_dispatch(
        TOOLS_BY_NAME["map"],
        payload,
        settings=None,
        shutdown_event=None,
        job_store=job_store,
    )
    assert result.is_error is True
    assert isinstance(result.structured, dict)
    assert result.structured["code"] == "chunking_not_supported_on_map"
    details = result.structured["details"]
    assert isinstance(details, dict)
    assert details["field"] == "policy.chunking"
