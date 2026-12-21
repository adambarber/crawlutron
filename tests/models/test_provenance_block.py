"""Unsigned ProvenanceBlock: exact fields, allowlisted reads, honest nulls, and schema pins."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import pathlib
from typing import cast

import pytest

import crawlutron.models.provenance_block as provenance_module
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.json_value import JsonValue
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.vocabulary.identity import USER_AGENT_TOKEN
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from crawlutron_rest.discovery.capabilities import OUTPUT_FIELDS, capabilities_payload
from tests._result_builders import engine_result

_EXPECTED_FIELDS = [
    "schema_version",
    "strategy",
    "ua_token",
    "robots_allowed",
    "robots_evaluation",
    "robots_source_url",
    "raw_content_sha256",
    "extracted_content_sha256",
]
_ROBOTS_BLOCK: dict[str, JsonValue] = {
    "url": "https://example.com/robots.txt",
    "allowed": False,
    "crawl_delay_seconds": 1.5,
    "sitemaps": ["https://example.com/sitemap.xml"],
    "reused_from_engine": False,
    "evaluation": "evaluated",
}


def _sha256(*parts: str) -> str:
    """The delta-fingerprint construction over non-empty delivered fields."""
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()


def _result_with_robots(**extra: JsonValue) -> UnifiedCrawlResult:
    """One built result carrying a complete allowlisted robots diagnostics block."""
    item = engine_result(
        "https://example.com/a",
        "rendered",
        selected_strategy=HTTP_DECLARED_CRAWLER,
        html="<html><body>body</body></html>",
        markdown="# Title\nbody",
        text="body",
        diagnostics=cast("CrawlDiagnostics", {"robots": {**_ROBOTS_BLOCK, **extra}}),
    )
    from crawlutron.service.response_shaping import build_unified_result

    return build_unified_result(item)


def test_from_result_reads_exact_allowlisted_fields():
    """Exact values from result fields; kills a dropped or invented field."""
    result = _result_with_robots()
    assert ProvenanceBlock.from_result(result) == ProvenanceBlock(
        schema_version="1",
        strategy=result.selected_strategy,
        ua_token=USER_AGENT_TOKEN,
        robots_allowed=False,
        robots_evaluation="evaluated",
        robots_source_url="https://example.com/robots.txt",
        raw_content_sha256=_sha256("<html><body>body</body></html>"),
        extracted_content_sha256=_sha256("# Title\nbody", "body"),
    )
    assert ProvenanceBlock.from_result(result).model_dump() == {
        "schema_version": "1",
        "strategy": result.selected_strategy,
        "ua_token": "crawlutron",
        "robots_allowed": False,
        "robots_evaluation": "evaluated",
        "robots_source_url": "https://example.com/robots.txt",
        "raw_content_sha256": _sha256("<html><body>body</body></html>"),
        "extracted_content_sha256": _sha256("# Title\nbody", "body"),
    }


def test_provenance_field_set_is_exact_and_omits_forbidden_fields():
    """Exact key allowlist; mutant adding fetched_at/pins/policy digest reds."""
    assert list(ProvenanceBlock.model_fields) == _EXPECTED_FIELDS
    assert set(ProvenanceBlock.model_fields) == set(_EXPECTED_FIELDS)
    for omitted in (
        "fetched_at",
        "pins",
        "hop_chain",
        "credentials_used",
        "pattern_run",
        "policy_fingerprint",
        "content_hash",
        "robots",
    ):
        assert omitted not in ProvenanceBlock.model_fields, omitted


@pytest.mark.parametrize(
    "diagnostics",
    [
        {},
        {"robots": None},
        {"robots": "not-a-block"},
        {"robots": {"error": "secret-error", "unexpected": "secret"}},
        {
            "robots": {
                "allowed": "yes",
                "evaluation": 7,
                "url": 42,
                "crawl_delay_seconds": 1.5,
                "sitemaps": [],
                "reused_from_engine": False,
            }
        },
    ],
)
def test_absent_or_malformed_robots_diagnostics_stay_honestly_null(
    diagnostics: dict[str, JsonValue],
):
    """Missing/non-dict/wrong-typed robots never crash and never fabricate; kills fallback defaults."""
    base = _result_with_robots()
    result = base.model_copy(update={"diagnostics": diagnostics})
    provenance = ProvenanceBlock.from_result(result)
    assert provenance.robots_allowed is None
    assert provenance.robots_evaluation is None
    assert provenance.robots_source_url is None


def test_partial_robots_block_projects_only_its_present_allowlisted_fields():
    """A partial valid block yields its present values and nulls for absent ones; kills crash."""
    base = _result_with_robots()
    result = base.model_copy(update={"diagnostics": {"robots": {"allowed": False, "evaluation": "disabled"}}})
    provenance = ProvenanceBlock.from_result(result)
    assert provenance.robots_allowed is False
    assert provenance.robots_evaluation == "disabled"
    assert provenance.robots_source_url is None


def _content_result(html: str | None, markdown: str | None, text: str | None) -> UnifiedCrawlResult:
    """A minimal result for content-hash projection tests."""
    return UnifiedCrawlResult(
        original_url="https://example.com/",
        status="success",
        classification="rendered",
        html=html,
        markdown=markdown,
        text=text,
    )


@pytest.mark.parametrize(
    ("html", "markdown", "text"),
    [
        (None, None, None),
        ("", "", ""),
        ("", None, None),
        (None, "", ""),
        (None, None, ""),
    ],
)
def test_empty_delivery_hashes_are_both_none(html, markdown, text):
    """No delivered content reports None, never sha256(""); kills empty-string hashing."""
    provenance = ProvenanceBlock.from_result(_content_result(html, markdown, text))
    assert provenance.raw_content_sha256 is None
    assert provenance.extracted_content_sha256 is None


@pytest.mark.parametrize(
    ("html", "markdown", "text", "raw", "extracted"),
    [
        ("<p>x</p>", None, None, _sha256("<p>x</p>"), None),
        (None, "# md", None, None, _sha256("# md")),
        (None, None, "plain text", None, _sha256("plain text")),
        ("<p>x</p>", "# md", "plain text", _sha256("<p>x</p>"), _sha256("# md", "plain text")),
    ],
)
def test_content_hashes_follow_delta_fingerprint_semantics(html, markdown, text, raw, extracted):
    """Raw hashes html and extracted hashes markdown/text NUL-joined; kills field swap/join drift."""
    provenance = ProvenanceBlock.from_result(_content_result(html, markdown, text))
    assert provenance.raw_content_sha256 == raw
    assert provenance.extracted_content_sha256 == extracted


def test_allowlisted_reads_exclude_headers_and_extra_diagnostics_secrets():
    """Headers and non-allowlisted diagnostics values never reach the block; kills a broad copy."""
    item = engine_result(
        "https://example.com/secret",
        "rendered",
        selected_strategy=HTTP_DECLARED_CRAWLER,
        html="<p>ok</p>",
        markdown="# ok",
        headers={"set-cookie": "session-secret", "authorization": "Bearer hidden"},
        diagnostics=cast(
            "CrawlDiagnostics",
            {
                "robots": {**_ROBOTS_BLOCK, "error": "secret-robots-error"},
                "headers": {"set-cookie": "session-secret"},
                "injected": "secret-diagnostic",
            },
        ),
    )
    from crawlutron.service.response_shaping import build_unified_crawl_response

    provenance = build_unified_crawl_response([item]).results[0].provenance
    assert provenance is not None
    dumped = provenance.model_dump()
    assert list(dumped) == _EXPECTED_FIELDS
    rendered = json.dumps(dumped)
    for secret in ("session-secret", "Bearer hidden", "secret-robots-error", "secret-diagnostic"):
        assert secret not in rendered
    assert ProvenanceBlock.from_result(build_unified_crawl_response([item]).results[0]).model_dump() == dumped


def test_unified_result_provenance_defaults_to_none_and_old_payload_replays_none():
    """Old stored envelopes without provenance revalidate to None; kills a required field."""
    result = UnifiedCrawlResult(
        original_url="https://example.com/",
        status="success",
        classification="rendered",
    )
    assert result.provenance is None
    old_payload = {
        "request_id": "r-old",
        "submitted_count": 1,
        "policy_schema_version": "2026-06-23",
        "success": True,
        "results": [
            {
                "original_url": "https://example.com/",
                "status": "success",
                "classification": "rendered",
            }
        ],
    }
    response = UnifiedCrawlResponse.model_validate(old_payload)
    assert response.results[0].provenance is None
    assert response.model_dump()["results"][0]["provenance"] is None


def test_capabilities_advertises_provenance_output_field_and_feature_without_receipts():
    """Capabilities carries provenance and no receipts flag; kills a missing or premature flag."""
    payload = capabilities_payload(CrawlerSettings.from_mapping())
    assert "provenance" in OUTPUT_FIELDS
    assert OUTPUT_FIELDS.count("provenance") == 1
    assert payload["output_fields"] == OUTPUT_FIELDS
    assert payload["features"]["provenance"] is True
    assert "receipts" not in payload["features"]


def test_sdk_crawl_response_results_remain_untyped_dicts():
    """SDK keeps results as dicts with extra keys tolerated; kills a typed mirror drift."""
    from crawlutron_sdk.models import CrawlResponse

    assert CrawlResponse.model_fields["results"].annotation == list[dict[str, object]]
    response = CrawlResponse.model_validate(
        {
            "request_id": "r",
            "submitted_count": 1,
            "policy_schema_version": "v",
            "success": True,
            "results": [{"original_url": "https://example.com/", "provenance": {"schema_version": "1"}}],
        }
    )
    assert response.results[0]["provenance"] == {"schema_version": "1"}


def test_provenance_surface_ratchet_row_bites_a_grown_symbol_set(monkeypatch):
    """The ratchet row rejects an added public symbol without a budget change; kills a stale row."""
    from tests.chokepoint_paths import REPO_ROOT
    from tests.invariants import test_public_surface as gate

    relative = "packages/core/src/crawlutron/models/provenance_block.py"
    assert (
        pathlib.Path(inspect.getsourcefile(provenance_module) or "").resolve()
        == (REPO_ROOT / relative).resolve()
    )
    budget = gate._OWNER_PUBLIC_SURFACE_RATCHET[relative]
    source = inspect.getsource(provenance_module)
    real_tree = ast.parse(source)
    assert gate._owner_surface_counts(real_tree) == budget
    grown_tree = ast.parse(source + "\n\nclass ExtraPublicSymbol:\n    pass\n")
    grown_counts = gate._owner_surface_counts(grown_tree)
    assert grown_counts == (budget[0] + 1, budget[1])
    monkeypatch.setattr(gate, "_OWNER_PUBLIC_SURFACE_RATCHET", {relative: budget})
    monkeypatch.setattr(gate, "_DECLARED_SURFACE_RATCHET", {})
    monkeypatch.setattr(gate, "canonical_tree", lambda _path: grown_tree)
    offenders = gate._surface_budget_offenders(grown=True)
    assert offenders == [
        f"{relative}: surface {budget[0] + 1}/{budget[0]}, entry points {budget[1]}/{budget[1]}"
    ]


def test_envelope_shape_invariant_bites_explicit_build_outside_response_shaping():
    """Planting UnifiedCrawlResponse outside the owner fires the rule; kills a disabled invariant."""
    from tests.chokepoint_paths import REPO_ROOT
    from tests.invariants.test_result_shape import CRAWL_RESPONSE_BUILT_ONLY_BY_THE_SHAPING_CHOKEPOINT

    path = REPO_ROOT / "packages/rest/src/crawlutron_rest/api/rogue_provenance.py"
    source = "def f(results):\n    return UnifiedCrawlResponse(request_id='r', results=results)\n"
    assert list(CRAWL_RESPONSE_BUILT_ONLY_BY_THE_SHAPING_CHOKEPOINT.find(ast.parse(source), path)) == [
        "packages/rest/src/crawlutron_rest/api/rogue_provenance.py:2 "
        "explicit UnifiedCrawlResponse(results=...) build"
    ]
