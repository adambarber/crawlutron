"""The argument-validation branch of tools/call returns one coded tool error."""

from __future__ import annotations

import json
from typing import cast

from pydantic import BaseModel, ValidationError

from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service.errors import ValidationRefusal
from crawlutron.service.field_hints import validation_refusal_for
from tests.mcp._tool_calls import handle_mcp_call


def _mcp_error_text(result) -> str:
    """Assert one tool-error result and return its text content."""
    assert result["isError"] is True
    content = result["content"]
    assert isinstance(content, list) and content
    assert isinstance(content[0], dict)
    text = content[0]["text"]
    assert isinstance(text, str)
    assert "structuredContent" not in result, result
    return text


def _refusal_for_model(model: type[BaseModel], **kwargs: object) -> ValidationRefusal:
    """Build the shared refusal for one model instantiated with bad arguments."""
    try:
        model(**kwargs)
    except ValidationError as error:
        return validation_refusal_for(error, model)
    raise AssertionError("expected a validation error")


def _structured_errors(refusal) -> list[dict[str, object]]:
    details = cast("dict[str, object]", refusal.details)
    return cast("list[dict[str, object]]", details["errors"])


async def test_invalid_arguments_answer_text_only_without_the_supplied_secret():
    """Kills a shaped error result: text is the only carrier, so a leak there is the wire.

    ``limit`` is a real field given a URL: a type error yields the constant message;
    never echoing the secret in the supplied argument.
    """
    result = await handle_mcp_call("list_jobs", {"limit": "https://user:s3cret@example.com/x"})
    text = _mcp_error_text(result)
    assert text == "Request validation failed"
    wire = json.dumps(result)
    assert "s3cret" not in wire
    assert "[REDACTED]" not in wire, "the refusal never echoes the supplied argument at all"


async def test_crawl_tool_mistyped_argument_names_nearest_field():
    """A mistyped crawl argument names the nearest accepted field with canonical wording.

    MCP and REST share the single typed owner, so the wire text is the canonical
    REST refusal message, not a divergent MCP spelling.
    """
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "urll": "https://example.com/"})
    text = _mcp_error_text(result)
    assert text == "Request validation failed: 'urll' is not a field of this request; did you mean 'url'?"


async def test_mcp_crawl_nested_validators_typo():
    """MCP crawl shares CrawlRequest with REST: nested validators typo names the field."""
    result = await handle_mcp_call(
        "crawl",
        {
            "url": "https://example.com/",
            "validators": {"https://example.com/": {"if_none_matchx": "x"}},
        },
    )
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: 'if_none_matchx' is not a field of this request; "
        "did you mean 'if_none_match'?"
    )


async def test_mcp_render_options_typo():
    """MCP render shares RenderRequest with REST: nested options typo names the field."""
    result = await handle_mcp_call(
        "render", {"url": "https://example.com/", "options": {"timeout_secondsx": 5}}
    )
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: 'timeout_secondsx' is not a field of this request; "
        "did you mean 'timeout_seconds'?"
    )


async def test_mcp_unknown_key_lists_the_schema():
    """MCP crawl unknown top-level key (CrawlRequest over the 8-key bound) lists the schema."""
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "zzz_field": 1})
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: 'zzz_field' is not a field of this request; "
        "accepted fields are listed in the request schema."
    )


async def test_mcp_no_near_neighbor_omits_hint():
    """No near neighbour: hint is omitted and no spelling is invented."""
    result = await handle_mcp_call("render", {"url": "https://example.com/", "zzz_field": 1})
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: 'zzz_field' is not a field of this request; "
        "accepted fields are listed in the request schema."
    )


async def test_mcp_over_bound_hint_without_accepted():
    """CrawlRequest is over the 8-key bound: hint computed from the full key set,
    accepted omitted."""
    refusal = _refusal_for_model(CrawlRequest, url="https://example.com/", urll="https://example.com/")
    errors = _structured_errors(refusal)
    assert len(errors) == 1
    error = errors[0]
    assert error["loc"] == ["urll"]
    assert error["msg"] == "Extra inputs are not permitted"
    assert error["hint"] == "url"
    assert "accepted" not in error
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "urll": "https://example.com/"})
    expected = "Request validation failed: 'urll' is not a field of this request; did you mean 'url'?"
    assert _mcp_error_text(result) == expected


async def test_mcp_structured_errors_include_loc_hint_accepted():
    """Structured MCP refusal entries carry loc, msg, hint and the rendered accepted set."""
    from crawlutron.models.render_request import RenderRequest

    refusal = _refusal_for_model(RenderRequest, url="https://example.com/", options={"timeout_secondsx": 5})
    errors = _structured_errors(refusal)
    assert len(errors) == 1
    error = errors[0]
    assert error["loc"] == ["options", "timeout_secondsx"]
    assert error["msg"] == "Extra inputs are not permitted"
    assert error["hint"] == "timeout_seconds"
    assert error["accepted"] == [
        "include_html",
        "include_text",
        "max_retries",
        "respect_robots",
        "timeout_seconds",
    ]
