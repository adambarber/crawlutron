"""The argument-validation branch of tools/call returns one coded tool error."""

from __future__ import annotations

import json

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


async def test_invalid_arguments_answer_text_only_without_the_supplied_secret():
    """Kills a shaped error result: text is the only carrier, so a leak there is the wire."""
    result = await handle_mcp_call("list_jobs", {"limit": "https://user:s3cret@example.com/x"})
    text = _mcp_error_text(result)
    assert "limit:" in text
    wire = json.dumps(result)
    assert "s3cret" not in wire
    assert "[REDACTED]" not in wire, "the refusal never echoes the supplied argument at all"


async def test_crawl_tool_mistyped_argument_names_nearest_field():
    """A mistyped crawl argument names the nearest accepted field instead of dead-ending."""
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "urll": "https://example.com/"})
    text = _mcp_error_text(result)
    assert text == "urll: Extra inputs are not permitted; did you mean 'url'?"
