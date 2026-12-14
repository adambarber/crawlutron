"""A replay tool's running answer must fit the ``outputSchema`` its tool declares."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from crawlutron.models.crawl_result_request import CrawlResultRequest
from crawlutron.models.json_value import JsonValue
from crawlutron.models.trace_response import TraceResponse
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.service.errors import ValidationRefusal
from crawlutron_mcp.handlers import dispatch as tool_dispatch
from crawlutron_mcp.registry import TOOLS_BY_NAME
from crawlutron_mcp.running_state import RunningCrawlState
from crawlutron_mcp.tool_results import ToolResult, tool_error_result

#: The replay tools: the two stored-record read doors a client polls.
_REPLAY_TOOLS = ("read_crawl_result", "read_crawl_trace")


def _branches(schema: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    """Resolve every ``anyOf`` branch, following ``$ref`` into ``$defs``."""
    any_of = schema.get("anyOf")
    assert isinstance(any_of, list), f"a replay tool declares an alternative answer: {schema}"
    defs = schema.get("$defs")
    assert isinstance(defs, dict), schema
    resolved: list[dict[str, JsonValue]] = []
    for branch in any_of:
        assert isinstance(branch, dict), branch
        ref = branch.get("$ref")
        target = defs.get(ref.rsplit("/", 1)[-1]) if isinstance(ref, str) else branch
        assert isinstance(target, dict), branch
        resolved.append(target)
    return resolved


def _running_branch(spec_name: str) -> dict[str, JsonValue]:
    """The declared branch that admits the running answer."""
    schema = TOOLS_BY_NAME[spec_name].output_schema
    assert schema is not None, spec_name
    for branch in _branches(schema):
        properties = branch.get("properties")
        assert isinstance(properties, dict), branch
        status = properties.get("status")
        if isinstance(status, dict) and status.get("const") == "running":
            return branch
    raise AssertionError(f"{spec_name} declares no running answer: {schema}")


async def _running_payload(name: str, job_store) -> JsonValue:
    """Drive the real read door against a crawl that has not finished yet."""
    await job_store.acreate_single_shot("crawl_in_flight", "http://example.com/", {})
    result = await tool_dispatch(
        TOOLS_BY_NAME[name],
        CrawlResultRequest(request_id="crawl_in_flight"),
        settings=None,
        shutdown_event=None,
        job_store=job_store,
    )
    assert result.is_error is False, result
    return result.structured


@pytest.mark.parametrize("name", _REPLAY_TOOLS)
async def test_every_running_answer_fits_its_declared_output_schema(name: str, job_store) -> None:
    """Kills a success-only declaration, and a state that loses a declared field.

    The expected shape is pinned here, not read from the model that builds the branch.
    Mutants: a success-only declaration reds this row; so does dropping ``crawl_status``.
    """
    payload = await _running_payload(name, job_store)
    assert isinstance(payload, dict), payload
    assert RunningCrawlState.model_validate(payload).status == "running", payload
    branch = _running_branch(name)
    properties = branch["properties"]
    assert isinstance(properties, dict), branch
    assert set(properties) == {"status", "request_id", "crawl_status"}, branch
    status = properties["status"]
    assert isinstance(status, dict) and status.get("const") == "running", branch
    required = branch["required"]
    assert isinstance(required, list), branch
    assert set(required) == {"request_id", "crawl_status"}, branch
    assert set(payload) <= set(properties), payload


def test_every_replay_tool_declares_the_running_alternative() -> None:
    """Kills fixing one reader only: both replay tools declare the same union.

    Mutant: reverting either tool to the success schema alone reds this census.
    """
    declared = {name: TOOLS_BY_NAME[name].output_schema for name in _REPLAY_TOOLS}
    schemas = set()
    for name, schema in declared.items():
        assert schema is not None, name
        branch = _running_branch(name)
        schemas.add(repr(sorted(branch)))
    assert len(schemas) == 1, f"the replay tools declare different running shapes: {declared}"


def test_the_success_branch_still_describes_the_stored_record() -> None:
    """Kills a union that drops the success half: each record schema must survive."""
    for name, model in (
        ("read_crawl_result", UnifiedCrawlResponse),
        ("read_crawl_trace", TraceResponse),
    ):
        schema = TOOLS_BY_NAME[name].output_schema
        assert schema is not None
        record = next(branch for branch in _branches(schema) if branch.get("title") == model.__name__)
        properties = record.get("properties")
        assert isinstance(properties, dict), record
        assert set(properties) == set(model.model_fields), record


def test_the_running_state_is_a_bounded_model() -> None:
    """The state's own contract: exactly three fields, and status is pinned."""
    assert set(RunningCrawlState.model_fields) == {"status", "request_id", "crawl_status"}
    assert issubclass(RunningCrawlState, BaseModel)


def test_an_error_result_publishes_no_structured_content_but_keeps_its_envelope() -> None:
    """Kills a wire-only guard: the publish decision lives on the object.

    Mutant: ``wire_structured`` returning ``self.structured`` unconditionally puts a
    success-shaped envelope beside ``isError``, which a client's schema check rejects.
    """
    refusal = tool_error_result(ValidationRefusal("validation_error", "bad url", {}))
    assert refusal.structured is not None, "the other doors read this coded envelope"
    assert refusal.wire_structured() is None, refusal
    assert ToolResult(text="ok", structured={"ok": True}).wire_structured() == {"ok": True}
