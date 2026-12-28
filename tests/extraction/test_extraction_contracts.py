"""Public-door tests for schema-first extraction contracts (issue #782 slice 1)."""

from __future__ import annotations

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
    with pytest.raises(ValueError) as exc:
        payload: dict[str, JsonValue] = {**_CONTRACT_PAYLOAD, "fallback": "llm"}
        validate_wire_policy({"extraction_contracts": [payload]}, None)
    assert "invalid_policy_extraction_contracts" in str(exc.value)


def test_compile_refusals():
    # over-cap contracts
    with pytest.raises(ValueError):
        validate_wire_policy({"extraction_contracts": [_contract().model_dump() for _ in range(17)]}, None)
    # pattern > 256
    with pytest.raises(ValueError):
        compile_schema({"type": "string", "pattern": "a" * 300})
    # unclosed group
    with pytest.raises(ValueError):
        compile_schema({"type": "string", "pattern": "(unclosed"})
    # $ref cycle
    with pytest.raises(ValueError):
        compile_schema(
            {
                "type": "object",
                "$defs": {"a": {"$ref": "#/$defs/a"}},
                "properties": {"x": {"$ref": "#/$defs/a"}},
            }
        )
    # unknown keyword
    with pytest.raises(ValueError):
        compile_schema({"type": "object", "foo": "bar"})
    # empty selectors
    with pytest.raises(ValueError):
        ExtractionContract(
            name="e", schema_={"type": "object", "properties": {"t": {"type": "string"}}}, selectors={}
        )
    # required bad type
    with pytest.raises(ValueError):
        compile_schema({"type": "object", "properties": {"t": {"type": "string"}}, "required": 5})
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


def test_missing_ref_target_reports_violation():
    with pytest.raises(ValueError) as exc:
        compile_schema({"type": "object", "properties": {"x": {"$ref": "#/$defs/Nope"}}})
    assert "names no $defs entry" in str(exc.value)


def test_integer_rejects_float_and_pattern_is_search():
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
