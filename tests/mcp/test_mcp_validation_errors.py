"""The argument-validation branch of tools/call returns one coded tool error (#2305)."""

from __future__ import annotations

import json
from typing import cast

from pydantic import BaseModel, ValidationError

from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.credential import Credential
from crawlutron.models.fetch_validators import FetchValidators
from crawlutron.models.job_list_request import JobListRequest
from crawlutron.models.json_value import JsonValue
from crawlutron.models.render_options_request import RenderOptionsRequest
from crawlutron.models.render_request import RenderRequest
from crawlutron.service.field_hints import LocRoot, validation_refusal_for
from tests.mcp._tool_calls import handle_mcp_call

_FETCH_VALIDATOR_KEYS = tuple(sorted(FetchValidators.model_fields))
_CREDENTIAL_KEYS = tuple(sorted(Credential.model_fields))
_RENDER_OPTION_KEYS = tuple(sorted(RenderOptionsRequest.model_fields))


def _mcp_error_text(result) -> str:
    """Assert the exact error wire shape (no structuredContent) and return its text."""
    assert (result["resultType"], result["isError"], set(result)) == (
        "complete",
        True,
        {"_meta", "resultType", "content", "isError"},
    ), result
    content = result["content"]
    assert isinstance(content, list) and len(content) == 1
    item = content[0]
    assert isinstance(item, dict) and set(item) == {"type", "text"}
    assert item["type"] == "text"
    text = item["text"]
    assert isinstance(text, str)
    return text


def _refusal_for_model(model: type[BaseModel], payload: dict[str, object], *, root: LocRoot = LocRoot.MODEL):
    """Build the shared refusal for one model instantiated with bad arguments."""
    try:
        model(**payload)
    except ValidationError as error:
        return validation_refusal_for(error, model, root=root)
    raise AssertionError("expected a validation error")


def _structured_errors(refusal) -> list[dict[str, object]]:
    details = cast("dict[str, object]", refusal.details)
    assert set(details) == {"errors"}, refusal.details
    errors = cast("list[dict[str, object]]", details["errors"])
    return errors


async def test_invalid_arguments_answer_text_only_without_the_supplied_secret():
    """Kills a shaped error result: text is the only carrier, so a leak there is the wire.

    ``limit`` given a URL is a pydantic int-parse error: its message never echoes the
    supplied argument.
    """
    result = await handle_mcp_call("list_jobs", {"limit": "https://user:s3cret@example.com/x"})
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: at 'limit': "
        "Input should be a valid integer, unable to parse string as an integer"
    )
    wire = json.dumps(result)
    assert "s3cret" not in wire
    assert "[REDACTED]" not in wire, "the refusal never echoes the supplied argument at all"


async def test_crawl_tool_mistyped_argument_names_nearest_field():
    """Exact MCP contract: located field path plus canonical nearest-field sentence."""
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "urll": "https://example.com/"})
    text = _mcp_error_text(result)
    assert (
        text
        == "Request validation failed: at 'urll': 'urll' is not a field of this request; did you mean 'url'?"
    )


async def test_mcp_crawl_nested_validators_typo():
    """MCP crawl shares CrawlRequest with REST: nested validators typo names the field and accepted set."""
    assert _FETCH_VALIDATOR_KEYS == ("if_modified_since", "if_none_match")
    result = await handle_mcp_call(
        "crawl",
        {
            "url": "https://example.com/",
            "validators": {"https://example.com/": {"if_none_matchx": "x"}},
        },
    )
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: at 'validators'.'https://example.com/'.'if_none_matchx': "
        "'if_none_matchx' is not a field of this request; did you mean 'if_none_match'? "
        "accepted: if_modified_since, if_none_match"
    )


async def test_mcp_crawl_nested_credentials_typo():
    """Nested credentials map key is skipped and the Credential model supplies accepted."""
    assert _CREDENTIAL_KEYS == ("kind", "password", "token", "username")
    result = await handle_mcp_call(
        "crawl",
        {
            "url": "https://example.com/",
            "policy": {
                "credentials": {"https://example.com": {"kind": "bearer", "token": "x", "usernam": "x"}}
            },
        },
    )
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: at 'policy'.'credentials'.'https://example.com'.'usernam': "
        "'usernam' is not a field of this request; did you mean 'username'? "
        "accepted: kind, password, token, username"
    )


async def test_mcp_render_options_typo():
    """Exact contract: under-bound nested render options carry accepted sorted keys."""
    assert _RENDER_OPTION_KEYS == (
        "include_html",
        "include_text",
        "max_retries",
        "respect_robots",
        "timeout_seconds",
    )
    result = await handle_mcp_call(
        "render", {"url": "https://example.com/", "options": {"timeout_secondsx": 5}}
    )
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: at 'options'.'timeout_secondsx': "
        "'timeout_secondsx' is not a field of this request; did you mean 'timeout_seconds'? "
        "accepted: include_html, include_text, max_retries, respect_robots, timeout_seconds"
    )


async def test_mcp_unknown_key_over_bound_lists_the_schema():
    """CrawlRequest over the 8-key bound: schema-listing sentence, accepted absent."""
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "zzz_field": 1})
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: at 'zzz_field': 'zzz_field' is not a field of this request; "
        "accepted fields are listed in the request schema."
    )


async def test_mcp_no_near_neighbor_under_bound_lists_accepted():
    """RenderRequest under the bound: schema listing then the exact sorted accepted keys."""
    result = await handle_mcp_call("render", {"url": "https://example.com/", "zzz_field": 1})
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: at 'zzz_field': 'zzz_field' is not a field of this request; "
        "accepted fields are listed in the request schema. accepted: options, url, urls"
    )


async def test_mcp_root_validator_error_with_empty_loc_keeps_full_wire_text():
    """A model-level validator error has an empty loc path; the MCP text still names the root."""
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "urls": ["https://example.com/"]})
    text = _mcp_error_text(result)
    assert text == ("Request validation failed: at '': Value error, supply exactly one of 'url' or 'urls'")


async def test_mcp_over_bound_hint_without_accepted():
    """CrawlRequest is over the 8-key bound: hint computed from the full key set,
    accepted omitted."""
    refusal = _refusal_for_model(
        CrawlRequest, {"url": "https://example.com/", "urll": "https://example.com/"}
    )
    assert refusal.message == (
        "Request validation failed: at 'urll': 'urll' is not a field of this request; did you mean 'url'?"
    )
    errors = _structured_errors(refusal)
    assert errors == [
        {
            "loc": ["urll"],
            "msg": "Extra inputs are not permitted",
            "hint": "url",
        }
    ]
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", "urll": "https://example.com/"})
    assert _mcp_error_text(result) == refusal.message


async def test_mcp_structured_errors_include_loc_hint_accepted():
    """Structured MCP refusal entries carry exact key sets with loc, msg, hint, accepted."""
    refusal = _refusal_for_model(
        RenderRequest, {"url": "https://example.com/", "options": {"timeout_secondsx": 5}}
    )
    assert refusal.message == (
        "Request validation failed: at 'options'.'timeout_secondsx': "
        "'timeout_secondsx' is not a field of this request; did you mean 'timeout_seconds'? "
        "accepted: include_html, include_text, max_retries, respect_robots, timeout_seconds"
    )
    errors = _structured_errors(refusal)
    assert errors == [
        {
            "loc": ["options", "timeout_secondsx"],
            "msg": "Extra inputs are not permitted",
            "hint": "timeout_seconds",
            "accepted": list(_RENDER_OPTION_KEYS),
        }
    ]
    result = await handle_mcp_call(
        "render", {"url": "https://example.com/", "options": {"timeout_secondsx": 5}}
    )
    assert _mcp_error_text(result) == refusal.message


async def test_mcp_non_extra_pydantic_error_uses_the_pydantic_message():
    """Non-extra error uses the live pydantic message only; no supplied-value echo."""
    refusal = _refusal_for_model(JobListRequest, {"limit": 0})
    assert (
        refusal.message == "Request validation failed: at 'limit': Input should be greater than or equal to 1"
    )
    assert _structured_errors(refusal) == [
        {"loc": ["limit"], "msg": "Input should be greater than or equal to 1"}
    ]
    result = await handle_mcp_call("list_jobs", {"limit": 0})
    assert _mcp_error_text(result) == refusal.message


async def test_mcp_hostile_key_exact_repr_no_esc_no_accepted():
    """Hostile key keeps exact repr in path and sentence; no raw ESC, no accepted."""
    key = "\u001b[31mhost\u001b[0m"
    expected = (
        f"Request validation failed: at {key!r}: "
        f"{key!r} is not a field of this request; accepted fields are listed in the request schema."
    )
    result = await handle_mcp_call("crawl", {"url": "https://example.com/", key: 1})
    text = _mcp_error_text(result)
    assert text == expected
    assert "\x1b" not in text
    refusal = _refusal_for_model(CrawlRequest, {"url": "https://example.com/", key: 1})
    assert _structured_errors(refusal) == [
        {"loc": [key], "msg": "Extra inputs are not permitted", "hint": None}
    ]


async def test_mcp_map_key_url_secret_is_masked_too():
    """Map-key URL secrets are masked in the MCP located path the same as REST."""
    result = await handle_mcp_call(
        "crawl",
        {
            "url": "https://example.com/",
            "validators": {"https://user:s3cret@example.com/": {"if_none_matchx": "x"}},
        },
    )
    text = _mcp_error_text(result)
    assert text == (
        "Request validation failed: at 'validators'.'https://[REDACTED]@example.com/'.'if_none_matchx': "
        "'if_none_matchx' is not a field of this request; did you mean 'if_none_match'? "
        "accepted: if_modified_since, if_none_match"
    )
    assert "s3cret" not in json.dumps(result)
    assert "user:" not in text


async def test_mcp_value_error_branch_is_the_constant_refusal():
    """A dispatch ValueError keeps the constant MCP refusal text with no structuredContent."""
    result = await handle_mcp_call("policy_suggestions", {}, result_store=object())
    text = _mcp_error_text(result)
    assert text == "Request validation failed"


def test_shared_message_builder_skips_malformed_and_mcp_loc_less_entries():
    """Malformed entries and an MCP entry without loc stay quiet (constant refusal)."""
    from crawlutron.service.errors import ErrorDoor, validation_message_for

    entries = cast("list[JsonValue]", ["not-a-dict", {"msg": "x"}])
    assert validation_message_for(entries, ErrorDoor.MCP) == "Request validation failed"
    only_bad = cast("list[JsonValue]", ["not-a-dict"])
    assert validation_message_for(only_bad, ErrorDoor.REST) == "Request validation failed"
