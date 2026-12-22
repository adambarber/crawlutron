"""Mistyped request fields are refused with the nearest accepted field (#2305).

POST /v1/crawl and POST /v1/render share one validation seam.
"""

from typing import NotRequired, TypedDict, cast

import pytest

from crawlutron.models.json_value import JsonValue
from crawlutron.service.errors import validation_refusal
from crawlutron.service.field_hints import (
    FieldSuggestion,
    SuggestionPolicy,
    accepted_keys_for,
    nearest_accepted_field,
    suggest_fields,
)

CRAWL_KEYS = (
    "url",
    "urls",
    "policy",
    "validators",
    "async_mode",
    "webhook_url",
    "output_format",
    "changed_since",
    "baseline_request_id",
)

#: One offending error payload, declared once so the typing budget walks a declared
#: record instead of an undeclared Any dict; hint/accepted are NotRequired.


class _ErrorPayload(TypedDict, total=False):
    loc: list[str | int]
    msg: str
    hint: NotRequired[str | None]
    accepted: NotRequired[list[str]]


#: One refusal envelope's shape is the wire contract; not declared as a TypedDict so
#: this test module never redeclares the production ErrorResponse field set.
class _ErrorDetails(TypedDict):
    errors: list[_ErrorPayload]


_URLL_ERROR: _ErrorPayload = {
    "loc": ["body", "urll"],
    "msg": "Extra inputs are not permitted",
    "hint": "url",
}
_ZZZ_ERROR: _ErrorPayload = {
    "loc": ["body", "zzz_field"],
    "msg": "Extra inputs are not permitted",
    "hint": None,
}


def _errors(body: dict[str, object]) -> list[_ErrorPayload]:
    details = cast("dict[str, list[_ErrorPayload]]", body["details"])
    return details["errors"]


async def _post_crawl(async_client, path: str, payload: dict[str, object]) -> dict[str, object]:
    """POST one crawl/render body and return the parsed 422 body."""
    resp = await async_client.post(path, json=payload)
    assert resp.status_code == 422
    return resp.json()


class TestFieldHints:
    """The typed suggestion owner: deterministic, no regexes, no hand-typed lists."""

    def test_nearest_names_url(self):
        assert nearest_accepted_field("urll", CRAWL_KEYS) == "url"

    def test_nearest_names_max_pages(self):
        assert nearest_accepted_field("max_pagess", ("max_pages", "timeout_seconds")) == "max_pages"

    def test_two_typos_in_one_body_both_named(self):
        suggestions = suggest_fields(("urll", "outpu_format"), CRAWL_KEYS)
        assert suggestions == (
            FieldSuggestion(field="urll", hint="url", accepted=None),
            FieldSuggestion(field="outpu_format", hint="output_format", accepted=None),
        )

    def test_no_near_neighbor_invents_nothing(self):
        assert nearest_accepted_field("zzz_field", CRAWL_KEYS) is None

    def test_tie_breaks_by_sorted_order_not_input_order(self):
        assert nearest_accepted_field("axc", ("azc", "ayc")) == "ayc"
        assert nearest_accepted_field("axc", ("ayc", "azc")) == "ayc"

    def test_threshold_accepted_exactly_and_refused_just_below(self):
        assert nearest_accepted_field("abcd", ("xycd",), threshold=0.5) == "xycd"
        assert nearest_accepted_field("abcd", ("xycd",), threshold=0.5000001) is None

    def test_suggestion_policy_is_the_typed_policy(self):
        assert SuggestionPolicy.NEAREST == "nearest"

    def test_accepted_keys_rendered_only_up_to_the_limit(self):
        many = {f"field_{index}" for index in range(9)}
        assert accepted_keys_for(many) is None
        few = {f"field_{index}" for index in range(8)}
        assert accepted_keys_for(few) == tuple(sorted(few))


class TestValidationRefusalUnit:
    """The single seam: identical structured input renders identical output on any door."""

    def test_extra_error_names_the_nearest_field(self):
        refused = validation_refusal(ValueError("x"), errors=cast("list[JsonValue]", [_URLL_ERROR]))
        assert refused.status == 422
        assert refused.code == "validation_error"
        assert refused.message == (
            "Request validation failed: 'urll' is not a field of this request; did you mean 'url'?"
        )
        assert refused.details == {"errors": [_URLL_ERROR]}

    def test_extra_error_without_a_near_neighbor_lists_the_schema(self):
        refused = validation_refusal(ValueError("x"), errors=cast("list[JsonValue]", [_ZZZ_ERROR]))
        assert refused.message == (
            "Request validation failed: 'zzz_field' is not a field of this request; "
            "accepted fields are listed in the request schema."
        )
        assert refused.details == {"errors": [_ZZZ_ERROR]}

    def test_non_extra_error_stays_byte_identical(self):
        refused = validation_refusal(ValueError("supply exactly one of 'url' or 'urls'"))
        assert refused.message == "Request validation failed"
        assert refused.details == {"errors": [{"msg": "supply exactly one of 'url' or 'urls'"}]}

    def test_no_pydantic_internals_cross_the_door(self):
        refused = validation_refusal(
            ValueError("x"),
            errors=cast("list[JsonValue]", [_URLL_ERROR, _ZZZ_ERROR]),
        )
        details: _ErrorDetails = cast("_ErrorDetails", refused.details)
        errors_list: list[_ErrorPayload] = details["errors"]
        for error in errors_list:
            assert set(error) <= {"loc", "msg", "hint", "accepted"}, error
        assert "pydantic" not in refused.message
        assert errors_list[1]["hint"] is None

    def test_identical_input_renders_identically_for_every_door(self):
        errors = cast("list[JsonValue]", [_URLL_ERROR])
        first = validation_refusal(ValueError("x"), errors=errors)
        second = validation_refusal(ValueError("x"), errors=errors)
        assert (first.message, first.details) == (second.message, second.details)


class TestRemedyOverHttp:
    """Public-door rows: crawl and render share the single seam."""

    async def test_r1_urll_names_url_on_crawl(self, async_client):
        crawl = await _post_crawl(
            async_client, "/v1/crawl", {"url": "https://example.com/", "urll": "https://example.com/"}
        )
        assert crawl["code"] == "validation_error"
        assert crawl["message"] == (
            "Request validation failed: 'urll' is not a field of this request; did you mean 'url'?"
        )
        assert _errors(crawl) == [_URLL_ERROR]

    async def test_r2_nested_max_pagess_names_max_pages(self, async_client):
        limits = await _post_crawl(
            async_client,
            "/v1/crawl",
            {"url": "https://example.com/", "policy": {"limits": {"max_pagess": 2}}},
        )
        assert limits["message"] == (
            "Request validation failed: 'max_pagess' is not a field of this request; "
            "did you mean 'max_pages'?"
        )
        assert _errors(limits) == [
            {
                "loc": ["body", "policy", "limits", "max_pagess"],
                "msg": "Extra inputs are not permitted",
                "hint": "max_pages",
            }
        ]

    async def test_r3_two_typos_both_named_in_order(self, async_client):
        typos = await _post_crawl(
            async_client,
            "/v1/crawl",
            {"url": "https://example.com/", "urll": "https://example.com/", "outpu_format": "json"},
        )
        errors = _errors(typos)
        assert [error["hint"] for error in errors] == ["url", "output_format"]
        assert typos["message"] == (
            "Request validation failed: 'urll' is not a field of this request; did you mean 'url'? "
            "'outpu_format' is not a field of this request; did you mean 'output_format'?"
        )

    async def test_r4_non_extra_error_keeps_the_constant_message(self, async_client):
        options = await _post_crawl(
            async_client, "/v1/render", {"url": "https://example.com/", "options": "not-a-dict"}
        )
        assert options["message"] == "Request validation failed"
        error = _errors(options)[0]
        assert error["loc"] == ["body", "options"]
        assert isinstance(error["msg"], str) and error["msg"]
        assert error.get("hint") is None
        assert error.get("accepted") is None

    async def test_r5_zzz_field_refuses_and_invents_nothing(self, async_client):
        zzz = await _post_crawl(
            async_client,
            "/v1/crawl",
            {"url": "https://example.com/", "zzz_field": 1},
        )
        assert zzz["message"] == (
            "Request validation failed: 'zzz_field' is not a field of this request; "
            "accepted fields are listed in the request schema."
        )
        error = _errors(zzz)[0]
        assert error["hint"] is None
        assert "accepted" not in error

    async def test_r6_render_sibling_names_the_same_nearest_field(self, async_client):
        render = await _post_crawl(
            async_client, "/v1/render", {"url": "https://example.com/", "urll": "https://example.com/"}
        )
        assert render["message"] == (
            "Request validation failed: 'urll' is not a field of this request; did you mean 'url'?"
        )
        error = _errors(render)[0]
        assert error["hint"] == "url"
        assert error["accepted"] == ["options", "url", "urls"]

    async def test_r9_messages_match_across_doors(self, async_client):
        crawl = await _post_crawl(
            async_client, "/v1/crawl", {"url": "https://example.com/", "urll": "https://example.com/"}
        )
        render = await _post_crawl(
            async_client, "/v1/render", {"url": "https://example.com/", "urll": "https://example.com/"}
        )
        assert crawl["message"] == render["message"]
        assert crawl["code"] == render["code"] == "validation_error"

    @pytest.mark.parametrize(
        "key",
        ["\u001b[31mhost\u001b[0m", "x" * 400, "hos\u0165t"],
    )
    async def test_r10_hostile_keys_stay_safe_json(self, async_client, key: str):
        resp = await async_client.post("/v1/crawl", json={"url": "https://example.com/", key: 1})
        assert resp.status_code == 422
        assert b"\x1b" not in resp.content
        hostile = resp.json()
        assert hostile["code"] == "validation_error"
        assert _errors(hostile)[0]["hint"] is None
