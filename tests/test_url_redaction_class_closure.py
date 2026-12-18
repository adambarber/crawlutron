"""#2386 class closure: malformed percent names stay masked across sibling URL doors."""

from __future__ import annotations

import json
from html import escape

import pytest

from crawlutron.extraction.discovery import extract_discovered_links as core_discovered_links
from crawlutron.extraction.discovery import extract_js_endpoints
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.policy_manifest import PolicyDecision, PolicyManifest, PolicyRule
from crawlutron.models.serialization import from_wire, to_dict
from crawlutron.safety.validation import filter_js_endpoints
from crawlutron_extract import extract, extract_discovered_links, extract_records
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema
from crawlutron_extract.url_carrier import caller_visible_normalized
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from tests._nested_secret_fixtures import MALFORMED_SECRET_QUERIES

_POLICY = HostPolicy.unrestricted()


@pytest.mark.parametrize(
    "query",
    [
        "token=SECVAL7",
        "x%card_number=SECVAL7",
        "x%cacardnumber=SECVAL7",
        "q=a%80card_number=SECVAL7",
        "x%api_key=SECVAL7",
    ],
)
def test_caller_visible_normalized_keeps_the_literal_mask_marker(query):
    """Kills mutant: re-admission encoding [REDACTED] as %5BREDACTED%5D (#2386)."""
    admitted = NormalizedUrl(f"https://e.test/p?{query}", policy=_POLICY)
    visible = caller_visible_normalized(admitted, policy=_POLICY)
    assert "SECVAL7" not in visible.raw
    assert "[REDACTED]" in visible.raw and "%5BREDACTED%5D" not in visible.raw


def test_every_extraction_link_door_hides_malformed_percent_secrets():
    """Kills mutant: discovery links keeping a malformed-percent secret in carriers (#2386)."""
    source = NormalizedUrl("https://e.test/", policy=_POLICY)
    for query in MALFORMED_SECRET_QUERIES:
        html = f'<a href="https://e.test/p?{escape(query, quote=True)}">x</a>'
        package_links, _ = extract_discovered_links(html, source)
        for record in package_links:
            assert "SECVAL7" not in record.normalized_url.raw, query
            assert "SECVAL7" not in record.raw_href, query
            assert "[REDACTED]" in record.normalized_url.raw, query
        core_links, _count, _truncated = core_discovered_links(html, source)
        for core_link in core_links:
            assert "SECVAL7" not in core_link.url and "SECVAL7" not in core_link.normalized_url.raw, query
            assert "[REDACTED]" in core_link.normalized_url.raw, query
        extracted = extract(html.encode(), "text/html", url=source.raw)
        for extracted_link in extracted.links:
            assert "SECVAL7" not in str(extracted_link), query
            assert "[REDACTED]" in str(extracted_link) and "%5BREDACTED%5D" not in str(extracted_link)


def test_schema_link_field_hides_malformed_percent_secrets():
    """Kills mutant: FieldKind.LINK skipping the shared redaction door (#2386)."""
    field = FieldSpec("link", ".link", kind=FieldKind.LINK, attribute="href")
    schema = Schema(record=".record", fields=(field,))
    for query in ("x%card_number=SECVAL7", "x%cacardnumber=SECVAL7", "q=a%80card_number=SECVAL7"):
        html = f'<div class="record"><a class="link" href="/p?{escape(query, quote=True)}">l</a></div>'
        result = extract_records(html, schema, url="https://e.test/")
        rendered = json.dumps(result.records)
        assert "SECVAL7" not in rendered, query
        assert "[REDACTED]" in rendered and "%5BREDACTED%5D" not in rendered


def test_js_endpoints_hide_malformed_percent_secrets():
    """Kills mutant: JS endpoint diagnostics returning the admitted raw URL (#2386)."""
    source = NormalizedUrl("https://e.test/", policy=_POLICY)
    for query in ("x%card_number=SECVAL7", "x%cacardnumber=SECVAL7", "q=a%80card_number=SECVAL7"):
        html = f'<script>fetch("https://e.test/api?{escape(query, quote=True)}")</script>'
        endpoints = extract_js_endpoints(html, source, host_policy=_POLICY)
        rendered = json.dumps(endpoints)
        assert endpoints and "SECVAL7" not in rendered, query
        assert "[REDACTED]" in rendered
        filtered = filter_js_endpoints(
            [{"url": f"https://e.test/api?{query}"}], resolve_against=source, policy=_POLICY
        )
        assert "SECVAL7" not in json.dumps(filtered)
        assert "[REDACTED]" in json.dumps(filtered)


def test_policy_manifest_wire_url_masks_malformed_percent_secrets():
    """Kills mutant: policy manifest serializing a decision URL with its secret (#2386)."""
    decision = PolicyDecision(
        url="https://e.test/p?x%card_number=SECVAL7",
        verdict="denied",
        rule=PolicyRule.SCOPE,
    )
    manifest = PolicyManifest(decisions=[decision], decision_count=1)
    rendered = manifest.model_dump_json()
    assert "SECVAL7" not in rendered
    assert "[REDACTED]" in rendered


def test_stored_readmission_round_trips_malformed_and_masked_urls_unchanged():
    """Kills mutant: to_dict/from_wire re-canonicalizing a stored URL into a leak (#2386)."""
    source = NormalizedUrl("https://e.test/", policy=_POLICY)
    for query in ("x%card_number=SECVAL7", "token=SECVAL7"):
        normalized = NormalizedUrl(f"https://e.test/p?{query}", policy=_POLICY)
        link = DiscoveredLink(
            url=normalized.raw,
            normalized_url=normalized,
            text="x",
            rel=[],
            source_url=source,
            host="e.test",
            is_same_host=True,
        )
        restored = from_wire(type(link), to_dict(link), policy=_POLICY)
        assert restored.normalized_url.raw == normalized.raw
        assert restored == link
