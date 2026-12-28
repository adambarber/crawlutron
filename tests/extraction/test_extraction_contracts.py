"""Public-door tests for schema-first extraction contracts (issue #782 slice 1)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from crawlutron.admission.policy import validate_wire_policy
from crawlutron.extraction.contracts import compile_schema, evaluate_contracts
from crawlutron.models.extraction_contract import ExtractionContract
from crawlutron.models.json_value import JsonValue
from crawlutron.vocabulary.taxonomy import (
    CrawlClassification,
    is_transient_classification,
    status_for_classification,
)


def _contract(name: str = "c", **overrides):
    base = {
        "name": name,
        "schema": {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]},
        "selectors": {"title": {"css": "h1"}},
    }
    base.update(overrides)
    return ExtractionContract(**base)


_CONTRACT_PAYLOAD: dict[str, JsonValue] = {
    "name": "c",
    "schema": {"type": "object", "properties": {"t": {"type": "string"}}},
    "selectors": {"t": {"css": "h1"}},
}


def _missing_html_validation(blocks: Mapping[str, object] | None, name: str = "c") -> dict[str, object]:
    assert blocks is not None
    contract = cast(dict[str, object], blocks[name])
    validation = cast(dict[str, object], contract["validation"])
    assert validation["schema_valid"] is False
    assert validation["violations"] == [{"path": "#", "message": "html is required for contract evaluation"}]
    return contract


async def _browser_contract_result(*, html: str | None, text: str, selectors: dict[str, object]):
    from crawlutron.models.crawl_policy import CrawlPolicy
    from crawlutron.models.crawl_result import CrawlResult
    from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
    from crawlutron.transport.browser_result import browser_strategy_result
    from crawlutron.transport.strategy_request import StrategyRequest
    from crawlutron.vocabulary.strategies import BROWSER_HEADLESS
    from crawlutron.vocabulary.taxonomy import CrawlClassification
    from safe_url.host_policy import HostPolicy
    from safe_url.normalized_url import NormalizedUrl

    async def worker(job):
        attempt = CrawlStrategyAttempt(
            strategy=BROWSER_HEADLESS,
            status="success",
            classification=CrawlClassification.rendered,
            http_status=200,
            content_type="text/html",
            elapsed_ms=1,
            error=None,
        )
        return CrawlResult(
            url=job.url,
            attempt=attempt,
            final_url=job.url,
            html=html,
            text=text,
            attempts=1,
            domain=job.domain,
        )

    policy = CrawlPolicy(
        extraction_contracts=[
            {
                "name": "c",
                "schema": {
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                    "required": ["title"],
                },
                "selectors": selectors,
            }
        ]
    )
    req = StrategyRequest(
        original_url="http://example.test/",
        normalized_url=NormalizedUrl("http://example.test/", policy=HostPolicy.unrestricted()),
        strategy=BROWSER_HEADLESS,
        policy=policy,
        host_policy=HostPolicy.unrestricted(),
    )
    return await browser_strategy_result(request=req, browser_worker=worker)


def test_valid_contract_data_and_citations_exact_text():
    c = _contract()
    html = "<html><body><h1>Hello</h1></body></html>"
    blocks = evaluate_contracts(html, [c])
    assert blocks["c"].data == {"title": "Hello"}
    assert blocks["c"].citations == {"title": [{"selector": "h1", "kind": "css", "text": "Hello"}]}
    assert blocks["c"].validation == {"schema_valid": True, "violations": []}
    # no char offsets
    for entries in blocks["c"].citations.values():
        for entry in entries:
            assert set(entry) == {"selector", "kind", "text"}


def test_missing_required_is_contract_unsatisfied():
    """Mutant: contract unsatisfied classification/status mapping must hold."""
    c = _contract(
        schema={"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]},
        selectors={"title": {"css": "h2"}},
    )
    html = "<html><body><h1>Hello</h1></body></html>"
    blocks = evaluate_contracts(html, [c])
    assert blocks["c"].validation["schema_valid"] is False
    _violations = cast(list[dict[str, str]], blocks["c"].validation["violations"])
    assert any(v["path"] == "#" or "required" in v["message"] for v in _violations)
    assert CrawlClassification.contract_unsatisfied.value == "contract_unsatisfied"
    assert status_for_classification("contract_unsatisfied") == "failed"
    assert is_transient_classification("contract_unsatisfied") is False


def test_schema_mismatch_violations_path():
    c = _contract(
        schema={
            "type": "object",
            "properties": {"title": {"type": "string", "minLength": 10}},
            "required": ["title"],
        },
        selectors={"title": {"css": "h1"}},
    )
    html = "<html><body><h1>Hi</h1></body></html>"
    blocks = evaluate_contracts(html, [c])
    assert blocks["c"].validation["schema_valid"] is False
    _violations2 = cast(list[dict[str, str]], blocks["c"].validation["violations"])
    assert any("minLength" in v["message"] or "shorter" in v["message"] for v in _violations2)


def test_fallback_llm_refused_exact_code():
    """Mutant: fallback!='none' guard bypass must be killed (exact refusal code)."""
    with pytest.raises(ValueError) as exc:
        payload: dict[str, JsonValue] = {**_CONTRACT_PAYLOAD, "fallback": "llm"}
        validate_wire_policy({"extraction_contracts": [payload]}, None)
    assert "invalid_policy_extraction_contracts" in str(exc.value)


def test_empty_selectors_refused():
    """Mutant: empty selectors guard bypass must be killed."""
    with pytest.raises(ValueError) as exc:
        ExtractionContract(
            name="e",
            schema_={"type": "object", "properties": {"t": {"type": "string"}}},
            selectors={},
        )
    assert "contract must declare at least one selector field" in str(exc.value)


def test_compile_refusals():
    """Named mutants: pattern-cap/unknown-keyword/required-bad-type/empty-selectors refusals."""
    # over-cap contracts
    with pytest.raises(ValueError):
        validate_wire_policy({"extraction_contracts": [_CONTRACT_PAYLOAD for _ in range(17)]}, None)
    # pattern > 256 (mutant: pattern-cap-enforced)
    with pytest.raises(ValueError) as exc:
        compile_schema({"type": "string", "pattern": "a" * 300})
    assert "pattern exceeds 256 characters" in str(exc.value)
    # unclosed group
    with pytest.raises(ValueError):
        compile_schema({"type": "string", "pattern": "(unclosed"})
    # $ref cycle (direct): see dedicated test_ref_cycle_refused_direct_and_indirect
    # unknown keyword (mutant: unknown-keyword-refused)
    with pytest.raises(ValueError) as exc:
        compile_schema({"type": "object", "foo": "bar"})
    assert "unknown schema keyword 'foo'" in str(exc.value)
    # required bad type (mutant: required-bad-type-refused)
    with pytest.raises(ValueError) as exc:
        compile_schema({"type": "object", "properties": {"t": {"type": "string"}}, "required": 5})
    assert "required must be a list of strings" in str(exc.value)
    with pytest.raises(ValueError) as exc:
        compile_schema({"type": "object", "properties": {"t": {"type": "string"}}, "required": ["t", 1]})
    assert "required must be a list of strings" in str(exc.value)
    # invalid css selector
    with pytest.raises(ValueError):
        ExtractionContract(
            name="e2",
            schema_={"type": "object", "properties": {"t": {"type": "string"}}},
            selectors={"t": {"css": ":::"}},
        )
    # empty name
    with pytest.raises(ValueError):
        ExtractionContract(
            name="   ",
            schema_={"type": "object", "properties": {"t": {"type": "string"}}},
            selectors={"t": {"css": "h1"}},
        )


def test_ref_resolves():
    """Mutant: $ref resolution/validation path must be exercised (runtime $ref)."""
    c = ExtractionContract(
        name="r",
        schema_={
            "type": "object",
            "$defs": {"Status": {"enum": ["ok", "fail"]}},
            "properties": {"status": {"$ref": "#/$defs/Status"}},
        },
        selectors={"status": {"css": "h1"}},
    )
    html = "<html><body><h1>ok</h1></body></html>"
    blocks = evaluate_contracts(html, [c])
    assert blocks["r"].validation["schema_valid"] is True
    # refuse bad value
    html2 = "<html><body><h1>nope</h1></body></html>"
    blocks2 = evaluate_contracts(html2, [c])
    assert blocks2["r"].validation["schema_valid"] is False


def test_ref_cycle_direct_refused_exact_path():
    """Mutant: detect_ref_cycles no-op must be killed (direct cycle path)."""
    with pytest.raises(ValueError) as exc:
        compile_schema(
            {
                "type": "object",
                "$defs": {"a": {"$ref": "#/$defs/a"}},
                "properties": {"x": {"$ref": "#/$defs/a"}},
            }
        )
    assert str(exc.value) == "#/$defs/a: $ref cycle through #/$defs/a"


def test_ref_cycle_indirect_refused_exact_path():
    """Mutant: detect_ref_cycles no-op must be killed (indirect cycle path)."""
    defs = {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}}
    with pytest.raises(ValueError) as exc:
        compile_schema({"type": "object", "$defs": defs, "properties": {"x": {"$ref": "#/$defs/a"}}})
    assert str(exc.value) == "#/$defs/b: $ref cycle through #/$defs/a"


def test_missing_ref_target_reports_violation():
    """Mutant: missing $ref target compile guard bypass must be killed."""
    with pytest.raises(ValueError) as exc:
        compile_schema({"type": "object", "properties": {"x": {"$ref": "#/$defs/Nope"}}})
    assert "names no $defs entry" in str(exc.value)


def test_integer_rejects_float_and_pattern_is_search():
    """Mutant: integer bool/float acceptance and pattern fullmatch must be killed."""
    c = _contract(
        schema={
            "type": "object",
            "properties": {"n": {"type": "integer"}, "s": {"type": "string", "pattern": "a"}},
        },
        selectors={"n": {"css": "span.n"}, "s": {"css": "span.s"}},
    )
    html = '<html><body><span class="n">1.5</span><span class="s">zzzaa</span></body></html>'
    blocks = evaluate_contracts(html, [c])
    violations = cast(list[dict[str, str]], blocks["c"].validation["violations"])
    assert any(v["path"] == "#/n" and "integer" in v["message"] for v in violations)
    assert not any(v["path"] == "#/s" and "pattern" in v["message"] for v in violations)


def test_multiple_matches():
    """Selector many=True returns list/tuple values."""
    c = _contract(selectors={"title": {"css": "h1", "many": True}})
    html = "<html><body><h1>A</h1><h1>B</h1></body></html>"
    blocks = evaluate_contracts(html, [c])
    title_values = blocks["c"].data.get("title")
    assert isinstance(title_values, (list, tuple))
    assert list(title_values) == ["A", "B"]


def test_quiet_no_contracts():
    # empty list evaluates to empty
    assert evaluate_contracts("<html><body></body></html>", []) == {}


def test_stored_policy_roundtrip():
    from crawlutron.admission.policy import read_policy, stored_policy

    p = read_policy({"extraction_contracts": [_CONTRACT_PAYLOAD]}, None)
    dumped = stored_policy(p, None)
    p2 = read_policy(dumped, None)
    assert p.extraction_contracts == p2.extraction_contracts


def test_capabilities_features_contracts():
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_rest.discovery.capabilities import OUTPUT_FIELDS, capabilities_payload

    payload = capabilities_payload(CrawlerSettings.from_mapping())
    assert payload["features"]["contracts"] is True
    assert "contracts" in OUTPUT_FIELDS


@pytest.mark.asyncio
async def test_browser_strategy_contract_unsatisfied_mutant_killed():
    """Mutant: browser path skipping contract evaluation must be killed."""
    result = await _browser_contract_result(
        html="<html><body><h1>Hello</h1></body></html>",
        text="Hello",
        selectors={"title": {"css": "h2"}},
    )
    assert result.classification == CrawlClassification.contract_unsatisfied
    assert result.contracts is not None
    validation = cast(dict[str, object], cast(dict[str, object], result.contracts["c"])["validation"])
    assert validation["schema_valid"] is False


def test_selector_form_css_only_text_extraction():
    """P1-1: css-only selector extracts text."""
    c = _contract(selectors={"title": {"css": "h1"}})
    blocks = evaluate_contracts("<html><body><h1>Hello</h1></body></html>", [c])
    assert blocks["c"].data["title"] == "Hello"
    assert blocks["c"].validation["schema_valid"] is True


def test_selector_form_css_plus_attribute_extraction():
    """P1-1: css+attribute reads named attribute from css-matched nodes."""
    c = _contract(
        schema={"type": "object", "properties": {"href": {"type": "string"}}},
        selectors={"href": {"css": "a", "attribute": "href"}},
    )
    blocks = evaluate_contracts('<html><body><a href="/x">link</a></body></html>', [c])
    assert blocks["c"].data["href"] == "/x"
    assert blocks["c"].citations["href"][0]["kind"] == "attribute"
    assert blocks["c"].citations["href"][0]["selector"] == "a"
    assert blocks["c"].validation["schema_valid"] is True


def test_selector_form_attribute_only_refused_exact():
    """P1-1: attribute-only is refused with clear typed error."""
    with pytest.raises(ValueError) as exc:
        _contract(selectors={"href": {"attribute": "href"}})
    assert "field must declare 'css'; 'attribute' is optional and only valid with 'css'" in str(exc.value)


def test_selector_form_neither_refused_exact():
    """P1-1: missing css/attribute is refused."""
    with pytest.raises(ValueError) as exc:
        _contract(selectors={"x": {}})
    assert "field must declare 'css'" in str(exc.value)
    assert "optional and only valid with 'css'" not in str(exc.value)


def test_selector_css_present_attribute_missing_on_node_yields_violation():
    """P1-1: css matches but attribute absent => empty/required violation."""
    c = _contract(
        schema={"type": "object", "properties": {"href": {"type": "string"}}, "required": ["href"]},
        selectors={"href": {"css": "a", "attribute": "href", "required": True}},
    )
    blocks = evaluate_contracts("<html><body><a>no href</a></body></html>", [c])
    assert blocks["c"].data.get("href") is None
    violations = cast(list[dict[str, str]], blocks["c"].validation["violations"])
    assert any(v["path"] == "#/href" for v in violations) or any(
        "required selector field matched nothing" in v["message"] for v in violations
    )
    assert blocks["c"].validation["schema_valid"] is False


def test_compile_properties_required_without_type_object_refused_exact():
    """P1-2: properties/required without type:object refused at compile time (exact)."""
    with pytest.raises(ValueError) as exc:
        compile_schema({"properties": {"x": {"type": "string"}}, "required": ["x"]})
    assert str(exc.value) == (
        "#: schemas declaring 'properties' or 'required' must also declare type: 'object'"
    )


def test_compile_required_without_type_object_refused_exact():
    """P1-2: required without type:object refused at compile time (exact)."""
    with pytest.raises(ValueError) as exc:
        compile_schema({"required": ["x"]})
    assert str(exc.value) == (
        "#: schemas declaring 'properties' or 'required' must also declare type: 'object'"
    )


def test_compile_nested_properties_without_type_object_refused_exact():
    """P1-2: nested $defs/properties object missing type:object refused."""
    with pytest.raises(ValueError) as exc:
        compile_schema(
            {
                "type": "object",
                "$defs": {"Bad": {"properties": {"x": {"type": "string"}}}},
                "properties": {"x": {"$ref": "#/$defs/Bad"}},
            }
        )
    assert str(exc.value) == (
        "#/$defs/Bad: schemas declaring 'properties' or 'required' must also declare type: 'object'"
    )


def test_type_object_required_missing_field_reports_violation():
    """P1-2: valid type:object+required still reports missing field violation."""
    c = _contract(
        schema={"type": "object", "properties": {"t": {"type": "string"}}, "required": ["t"]},
        selectors={"t": {"css": "span.missing"}},
    )
    blocks = evaluate_contracts("<html><body><h1>x</h1></body></html>", [c])
    validation = blocks["c"].validation
    violations = cast(list[dict[str, str]], validation["violations"])
    assert any(v["path"] == "#/t" for v in violations)
    assert validation["schema_valid"] is False


def test_missing_html_contracts_unsatisfied_explicit_block():
    """P2: missing HTML with declared contracts yields explicit unsatisfied block."""
    from crawlutron.extraction.contracts import evaluate_contracts_blocks

    blocks, unsatisfied = evaluate_contracts_blocks(None, [_contract()])
    assert unsatisfied is True
    assert blocks is not None
    block = cast(dict[str, object], blocks["c"])
    validation = cast(dict[str, object], block["validation"])
    assert validation["schema_valid"] is False
    assert validation["violations"] == [{"path": "#", "message": "html is required for contract evaluation"}]
    assert block["data"] == {}
    assert block["citations"] == {}


async def test_browser_strategy_missing_html_contract_unsatisfied_public_door():
    """P2: browser public door - missing HTML with contracts is explicit unsatisfied."""
    result = await _browser_contract_result(html=None, text="no html", selectors={"title": {"css": "h1"}})
    contract = _missing_html_validation(result.contracts)
    assert contract["data"] == {}
    assert contract["citations"] == {}
    assert result.classification == CrawlClassification.contract_unsatisfied


async def test_http_strategy_missing_html_contract_unsatisfied_public_door():
    """P2: http public door - missing HTML with contracts is explicit unsatisfied."""
    from crawlutron.admission.policy import read_policy
    from crawlutron.transport.cache import HttpCache as _HttpCache
    from crawlutron.transport.http import http_strategy_result
    from crawlutron.transport.strategy_request import StrategyRequest
    from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
    from safe_url.host_policy import HostPolicy as _HostPolicy
    from safe_url.normalized_url import NormalizedUrl as _NormalizedUrl
    from tests._fetch_doubles import FetcherDouble as _FetcherDouble

    fetcher = _FetcherDouble(
        lambda _u, *_args: {"status": 200, "ctype": "application/json", "body": b'{"ok": true}'}
    )
    policy = read_policy(
        {
            "strategies": [HTTP_DECLARED_CRAWLER],
            "extraction_contracts": [
                {
                    "name": "c",
                    "schema": {"type": "object", "properties": {"title": {"type": "string"}}},
                    "selectors": {"title": {"css": "h1"}},
                }
            ],
        }
    )
    req = StrategyRequest(
        original_url="http://example.test/",
        normalized_url=_NormalizedUrl("http://example.test/", policy=_HostPolicy.unrestricted()),
        strategy=HTTP_DECLARED_CRAWLER,
        policy=policy,
        host_policy=_HostPolicy.unrestricted(),
    )
    result = await http_strategy_result(request=req, http_fetcher=fetcher, cache=_HttpCache())
    _missing_html_validation(result.contracts)
    # P2-2: non-HTML/missing-html contract path pins explicit unsatisfied classification.
    assert result.classification == "contract_unsatisfied"
    assert result.status == "failed"


async def test_http_304_not_modified_with_contracts_unsatisfied_public_door():
    """P1-1: 304 not_modified early return must not skip declared contracts."""
    from tests._fetch_doubles import FetcherDouble
    from tests._fetcher_factories import run_http_strategy

    fetcher = FetcherDouble(lambda url, *_: {"status": 304, "headers": {}, "body": b""})
    result = await run_http_strategy(
        url="http://example.test/",
        policy={
            "strategies": ["HTTP_DECLARED_CRAWLER"],
            "extraction_contracts": [
                {
                    "name": "c",
                    "schema": {"type": "object", "properties": {"title": {"type": "string"}}},
                    "selectors": {"title": {"css": "h1"}},
                }
            ],
        },
        http_fetcher=fetcher,
        caller_validators={"if_none_match": '"v1"'},
    )
    _missing_html_validation(result.contracts)
    assert result.classification == "contract_unsatisfied"


async def test_http_binary_no_text_with_contracts_unsatisfied_public_door():
    """P1-1: binary_no_text early return must not skip declared contracts."""
    from tests._fetch_doubles import FetcherDouble
    from tests._fetcher_factories import run_http_strategy

    fetcher = FetcherDouble(
        lambda url, *_: {
            "status": 200,
            "headers": {"content-type": "application/octet-stream"},
            "body": b"\x00\x01\x02\x03",
        }
    )
    result = await run_http_strategy(
        url="http://example.test/",
        policy={
            "strategies": ["HTTP_DECLARED_CRAWLER"],
            "extraction_contracts": [
                {
                    "name": "c",
                    "schema": {"type": "object", "properties": {"title": {"type": "string"}}},
                    "selectors": {"title": {"css": "h1"}},
                }
            ],
        },
        http_fetcher=fetcher,
    )
    _missing_html_validation(result.contracts)
    assert result.classification == "contract_unsatisfied"
