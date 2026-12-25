"""Mistyped request fields are refused with the nearest accepted field (#2305).

POST /v1/crawl and POST /v1/render share one validation seam; MCP tool arguments go
through the same seam.
"""

from typing import cast

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.credential import Credential
from crawlutron.models.discovery_config import DiscoveryConfig
from crawlutron.models.fetch_validators import FetchValidators
from crawlutron.models.json_value import JsonValue
from crawlutron.models.render_options_request import RenderOptionsRequest
from crawlutron.models.render_request import RenderRequest
from crawlutron.service.error_rendering import render_error
from crawlutron.service.errors import ErrorDoor, validation_refusal
from crawlutron.service.field_hints import (
    LocRoot,
    error_hint_for,
    nearest_accepted_field,
)

#: Accepted keys derived from the live model, never hand-typed.
CRAWL_KEYS = tuple(sorted(CrawlRequest.model_fields))
POLICY_LIMITS_KEYS = tuple(sorted(CrawlPolicyLimits.model_fields))
RENDER_OPTIONS_KEYS = tuple(sorted(RenderOptionsRequest.model_fields))
DISCOVERY_KEYS = tuple(sorted(DiscoveryConfig.model_fields))


def _errors(body: dict[str, object]) -> list[dict[str, object]]:
    details = cast("dict[str, list[dict[str, object]]]", body["details"])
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
        assert nearest_accepted_field("max_pagess", POLICY_LIMITS_KEYS) == "max_pages"

    def test_no_near_neighbor_invents_nothing(self):
        assert nearest_accepted_field("zzz_field", CRAWL_KEYS) is None

    def test_tie_breaks_by_sorted_order_not_input_order(self):
        assert nearest_accepted_field("axc", ("azc", "ayc")) == "ayc"
        assert nearest_accepted_field("axc", ("ayc", "azc")) == "ayc"

    def test_threshold_accepted_exactly_and_refused_just_below(self):
        assert nearest_accepted_field("abcd", ("xycd",), threshold=0.5) == "xycd"
        assert nearest_accepted_field("abcd", ("xycd",), threshold=0.5000001) is None

    def test_error_hint_for_extra_names_nearest(self):
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": ["body", "urll"], "msg": "x"},
            CrawlRequest,
            root=LocRoot.BODY,
        )
        assert entry.hint == "url"
        assert entry.accepted is None

    def test_error_hint_for_nested_render_options(self):
        entry = error_hint_for(
            {
                "type": "extra_forbidden",
                "loc": ["body", "options", "timeout_secondsx"],
                "msg": "x",
            },
            RenderRequest,
            root=LocRoot.BODY,
        )
        assert entry.hint == "timeout_seconds"
        assert entry.accepted == RENDER_OPTIONS_KEYS

    def test_error_hint_for_nested_policy_discovery(self):
        entry = error_hint_for(
            {
                "type": "extra_forbidden",
                "loc": ["body", "policy", "discovery", "robotsx"],
                "msg": "x",
            },
            CrawlRequest,
            root=LocRoot.BODY,
        )
        assert entry.hint == "robots"
        assert entry.accepted == DISCOVERY_KEYS

    def test_error_hint_for_fetch_validators_names_validator_field(self):
        # policy.validators is dict[str, FetchValidators]: walk into the value model,
        # skipping the dict key (a URL), never fall back to CrawlPolicy keys.
        entry = error_hint_for(
            {
                "type": "extra_forbidden",
                "loc": ["body", "validators", "https://example.com/", "if_none_matchx"],
                "msg": "x",
            },
            CrawlRequest,
            root=LocRoot.BODY,
        )
        assert entry.hint == "if_none_match"
        assert entry.accepted == tuple(sorted(FetchValidators.model_fields))

    def test_error_hint_for_credential_names_credential_field(self):
        # policy.credentials is dict[str, Credential]: walk into the value model,
        # skipping the dict key (an origin), never fall back to CrawlPolicy keys.
        entry = error_hint_for(
            {
                "type": "extra_forbidden",
                "loc": ["body", "policy", "credentials", "https://example.com", "usernam"],
                "msg": "x",
            },
            CrawlRequest,
            root=LocRoot.BODY,
        )
        assert entry.hint == "username"
        assert entry.accepted == tuple(sorted(Credential.model_fields))

    def test_error_hint_for_credential_unknown_field_keeps_model_keys(self):
        # Known model reached, no near neighbour: hint is None but accepted keeps the
        # reached model's keys -- never the parent CrawlPolicy keys ("scope").
        entry = error_hint_for(
            {
                "type": "extra_forbidden",
                "loc": ["body", "policy", "credentials", "https://example.com", "scop"],
                "msg": "x",
            },
            CrawlRequest,
            root=LocRoot.BODY,
        )
        assert entry.hint is None
        assert entry.accepted == tuple(sorted(Credential.model_fields))

    def test_error_hint_for_non_model_path_omits_accepted(self):
        # Walking into a non-model annotation mid-path yields the empty set: callers
        # omit ``accepted`` rather than fall back to parent keys.
        entry = error_hint_for(
            {
                "type": "extra_forbidden",
                "loc": ["body", "policy", "limits", "max_pages", "x"],
                "msg": "x",
            },
            CrawlRequest,
            root=LocRoot.BODY,
        )
        assert entry.hint is None
        assert entry.accepted is None

    def test_error_hint_for_non_extra_returns_empty(self):
        assert (
            error_hint_for({"type": "missing", "loc": ["body", "x"]}, CrawlRequest, root=LocRoot.BODY).hint
            is None
        )
        assert (
            error_hint_for(
                {"type": "missing", "loc": ["body", "x"]}, CrawlRequest, root=LocRoot.BODY
            ).accepted
            is None
        )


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
        details = cast("dict[str, object]", refused.details)
        errors_list: list[dict[str, object]] = cast("list[dict[str, object]]", details["errors"])
        for error in errors_list:
            assert set(error) <= {"loc", "msg", "hint", "accepted"}, error
        assert "pydantic" not in refused.message
        assert errors_list[1]["hint"] is None


class TestRenderErrorParity:
    """A hint-carrying refusal renders identically through REST/MCP/CLI/SDK."""

    def test_validation_refusal_renders_identically_across_all_four_doors(self):
        error = validation_refusal(ValueError("x"), errors=cast("list[JsonValue]", [_URLL_ERROR]))
        rendered = {door: render_error(error, door) for door in ErrorDoor}
        assert len(rendered) == 4
        base = rendered[ErrorDoor.REST]
        for door, value in rendered.items():
            assert value.code == base.code, door
            assert value.status == base.status, door
            assert value.message == base.message, door
            assert value.details == base.details, door


_URLL_ERROR = {"loc": ["body", "urll"], "msg": "Extra inputs are not permitted", "hint": "url"}
_ZZZ_ERROR = {"loc": ["body", "zzz_field"], "msg": "Extra inputs are not permitted", "hint": None}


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
        assert set(error) == {"loc", "msg"}, error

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
        assert error == {
            "loc": ["body", "zzz_field"],
            "msg": "Extra inputs are not permitted",
            "hint": None,
        }

    async def test_r6_render_sibling_names_the_same_nearest_field(self, async_client):
        render = await _post_crawl(
            async_client, "/v1/render", {"url": "https://example.com/", "urll": "https://example.com/"}
        )
        assert render["message"] == (
            "Request validation failed: 'urll' is not a field of this request; did you mean 'url'?"
        )
        error = _errors(render)[0]
        assert error == {
            "loc": ["body", "urll"],
            "msg": "Extra inputs are not permitted",
            "hint": "url",
            "accepted": ["options", "url", "urls"],
        }

    async def test_r11_nested_render_options_names_the_options_model(self, async_client):
        nested = await _post_crawl(
            async_client,
            "/v1/render",
            {"url": "https://example.com/", "options": {"timeout_secondsx": 5}},
        )
        assert nested["message"] == (
            "Request validation failed: 'timeout_secondsx' is not a field of this request; "
            "did you mean 'timeout_seconds'?"
        )
        error = _errors(nested)[0]
        assert error["hint"] == "timeout_seconds"
        assert error["accepted"] == list(RENDER_OPTIONS_KEYS)

    async def test_r12_nested_policy_discovery_names_the_discovery_model(self, async_client):
        nested = await _post_crawl(
            async_client,
            "/v1/crawl",
            {"url": "https://example.com/", "policy": {"discovery": {"robotsx": True}}},
        )
        assert nested["message"] == (
            "Request validation failed: 'robotsx' is not a field of this request; did you mean 'robots'?"
        )
        error = _errors(nested)[0]
        assert error["hint"] == "robots"
        assert error["accepted"] == list(DISCOVERY_KEYS)

    async def test_r13_policy_unknown_field_omits_accepted(self, async_client):
        """CrawlPolicy accepted omitted by 8-key rendering bound (13 fields)."""
        assert len(CrawlPolicy.model_fields) == 13
        nested = await _post_crawl(
            async_client,
            "/v1/crawl",
            {"url": "https://example.com/", "policy": {"zzz_field": 1}},
        )
        assert nested["message"] == (
            "Request validation failed: 'zzz_field' is not a field of this request; "
            "accepted fields are listed in the request schema."
        )
        error = _errors(nested)[0]
        assert error == {
            "loc": ["body", "policy", "zzz_field"],
            "msg": "Extra inputs are not permitted",
            "hint": None,
        }

    async def test_r14_nested_credential_names_the_credential_model(self, async_client):
        nested = await _post_crawl(
            async_client,
            "/v1/crawl",
            {
                "url": "https://example.com/",
                "policy": {"credentials": {"https://example.com": {"usernam": "x"}}},
            },
        )
        assert nested["message"] == (
            "Request validation failed: 'usernam' is not a field of this request; did you mean 'username'?"
        )
        errors = _errors(nested)
        usernam = [error for error in errors if cast("list[object]", error["loc"])[-1] == "usernam"]
        assert len(usernam) == 1, errors
        assert usernam[0]["hint"] == "username"
        assert usernam[0]["accepted"] == list(tuple(sorted(Credential.model_fields)))

    async def test_r15_nested_fetch_validators_names_the_validators_model(self, async_client):
        nested = await _post_crawl(
            async_client,
            "/v1/crawl",
            {
                "url": "https://example.com/",
                "validators": {"https://example.com/": {"if_none_matchx": "x"}},
            },
        )
        assert nested["message"] == (
            "Request validation failed: 'if_none_matchx' is not a field of this request; "
            "did you mean 'if_none_match'?"
        )
        error = _errors(nested)[0]
        assert error["hint"] == "if_none_match"
        assert error["accepted"] == list(tuple(sorted(FetchValidators.model_fields)))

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
        hostile = resp.json()
        assert hostile["code"] == "validation_error"
        error = _errors(hostile)[0]
        assert error == {
            "loc": ["body", key],
            "msg": "Extra inputs are not permitted",
            "hint": None,
        }
        assert "accepted" not in error
        message = hostile["message"]
        shown = "[REDACTED]" if key == "\u001b[31mhost\u001b[0m" else repr(key)
        assert message == (
            "Request validation failed: "
            f"{shown} is not a field of this request; accepted fields are listed in the request schema."
        )
        # The repr rendering never leaks a real control character onto the wire.
        assert "\x1b" not in message
