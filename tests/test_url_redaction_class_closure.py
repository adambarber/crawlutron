"""#2386 class closure: malformed percent names stay masked across sibling URL doors."""

from __future__ import annotations

from html import escape

import pytest

from crawlutron.extraction.discovery import extract_discovered_links as core_discovered_links
from crawlutron.extraction.discovery import extract_js_endpoints
from crawlutron.extraction.trees import html_diagnostics
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.policy_manifest import PolicyDecision, PolicyManifest, PolicyRule
from crawlutron.models.serialization import from_wire, to_dict
from crawlutron.safety.validation import filter_js_endpoints
from crawlutron_extract import extract, extract_discovered_links, extract_records
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema
from crawlutron_extract.url_carrier import caller_visible_normalized
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._nested_secret_fixtures import (
    CLOSING_TAG_SUFFIXES,
    MALFORMED_SECRET_QUERIES,
    MASKED_VALUE_TAILS,
    PERCENT_INSERTION_QUERIES,
)

_POLICY = HostPolicy.unrestricted()
_SOURCE = NormalizedUrl("https://e.test/", policy=_POLICY)


def _expected(query: str) -> str:
    """The exact redacted form of a ``name=SECVAL7`` query (raw name preserved)."""
    return f"https://e.test/p?{query.rsplit('=', 1)[0]}=[REDACTED]"


def _assert_discovery_links(html: str, expected: str) -> None:
    """Assert both extraction link doors return one exact masked URL."""
    package_links, _ = extract_discovered_links(html, _SOURCE)
    assert [(r.normalized_url.raw, r.raw_href) for r in package_links] == [(expected, expected)]
    core_links, _count, _truncated = core_discovered_links(html, _SOURCE)
    assert [(c.url, c.normalized_url.raw) for c in core_links] == [(expected, expected)]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("token=SECVAL7", "https://e.test/p?token=[REDACTED]"),
        ("x%card_number=SECVAL7", "https://e.test/p?x%card_number=[REDACTED]"),
        ("x%cacardnumber=SECVAL7", "https://e.test/p?x%cacardnumber=[REDACTED]"),
        ("q=a%80card_number=SECVAL7", "https://e.test/p?q=a%80card_number=[REDACTED]"),
        ("x%api_key=SECVAL7", "https://e.test/p?x%api_key=[REDACTED]"),
    ],
)
def test_caller_visible_normalized_keeps_the_literal_mask_marker(query, expected):
    """Kills mutant: re-admission encoding [REDACTED] as %5BREDACTED%5D (#2386)."""
    admitted = NormalizedUrl(f"https://e.test/p?{query}", policy=_POLICY)
    assert caller_visible_normalized(admitted, policy=_POLICY).raw == expected


def _assert_percent_extraction_doors(query: str, expected: str, escaped: str, schema: Schema) -> None:
    """Assert discovery, extraction, form/frame, metadata, and schema doors for one query."""
    html = f'<a href="{escape(expected.replace("[REDACTED]", "SECVAL7"), quote=True)}">x</a>'
    _assert_discovery_links(html, expected)
    extracted = extract(html.encode(), "text/html", url=_SOURCE.raw)
    assert [str(link) for link in extracted.links] == [expected]
    assert extracted.markdown == f"[x]({expected})"
    form_html = f'<form action="/p?{escaped}"></form><iframe src="https://e.test/p?{escaped}"></iframe>'
    diagnostics = html_diagnostics(form_html, _SOURCE)
    form = diagnostics["forms"][0]
    frame = diagnostics["frames"][0]
    assert (form["action"], form["normalized_action"]) == (expected, expected)
    assert (frame["url"], frame["normalized_url"]) == (expected, expected)
    extracted_form = extract(form_html.encode(), "text/html", url=_SOURCE.raw)
    raw_name = query.rsplit("=", 1)[0]
    assert extracted_form.forms[0]["action"] == f"/p?{raw_name}=[REDACTED]"
    assert extracted_form.frames[0]["src"] == expected
    meta_html = (
        f'<html><head><link rel="canonical" href="/p?{escaped}">'
        f'<meta property="og:url" content="https://e.test/p?{escaped}">'
        "</head><body>hi</body></html>"
    ).encode()
    metadata = extract(meta_html, "text/html", url=_SOURCE.raw).metadata
    assert (metadata["canonical_url"], metadata["og_url"]) == (expected, expected)
    record_html = f'<div class="record"><a class="link" href="/p?{escaped}">l</a></div>'
    assert extract_records(record_html, schema, url=_SOURCE.raw).records == ({"link": expected},)


def _assert_percent_js_and_manifest(query: str, expected: str, escaped: str) -> None:
    """Assert JS endpoint filtering and policy-manifest serialization for one query."""
    js_html = f'<script>fetch("https://e.test/p?{escaped}")</script>'
    assert extract_js_endpoints(js_html, _SOURCE, host_policy=_POLICY) == [{"url": expected}]
    assert filter_js_endpoints(
        [{"url": f"https://e.test/p?{query}"}], resolve_against=_SOURCE, policy=_POLICY
    ) == [{"url": expected}]
    decision = PolicyDecision(url=f"https://e.test/p?{query}", verdict="denied", rule=PolicyRule.SCOPE)
    manifest = PolicyManifest(decisions=[decision], decision_count=1)
    assert manifest.model_dump()["decisions"][0]["url"] == expected
    assert manifest.model_dump_json() == (
        '{"decisions":[{"url":"' + expected + '","verdict":"denied","rule":"scope","classification":null}],'
        '"decisions_truncated":false,"decision_count":1}'
    )


def test_percent_insertion_matrix_masks_every_sibling_door_exactly():
    """Kills mutant: malformed-variant whole-escape drop hiding percent-inserted roster names."""
    schema = Schema(
        record=".record", fields=(FieldSpec("link", ".link", kind=FieldKind.LINK, attribute="href"),)
    )
    for query in PERCENT_INSERTION_QUERIES:
        expected = _expected(query)
        escaped = escape(query, quote=True)
        admitted = NormalizedUrl(f"https://e.test/p?{query}", policy=_POLICY)
        assert admitted.raw == f"https://e.test/p?{query}"
        assert caller_visible_normalized(admitted, policy=_POLICY).raw == expected
        _assert_percent_extraction_doors(query, expected, escaped, schema)
        _assert_percent_js_and_manifest(query, expected, escaped)


def test_malformed_nested_query_matrix_has_exact_redacted_strings():
    """Kills mutant: nested malformed query values leaking through sibling extraction doors."""
    for query in MALFORMED_SECRET_QUERIES:
        expected = f"https://e.test/p?{query[: -len('SECVAL7')]}[REDACTED]"
        html = f'<a href="https://e.test/p?{escape(query, quote=True)}">x</a>'
        _assert_discovery_links(html, expected)
        assert extract(html.encode(), "text/html", url=_SOURCE.raw).markdown == f"[x]({expected})"


@pytest.mark.parametrize(
    ("tail", "suffix"), [(tail, suffix) for tail in MASKED_VALUE_TAILS for suffix in CLOSING_TAG_SUFFIXES]
)
def test_closing_tag_suffix_matrix_fails_closed_with_exact_strings(tail, suffix):
    """Kills mutant: HTML envelope accepting SECVAL7 content between > and </tag> (#2386)."""
    token = f"token=[REDACTED]{tail}{suffix}"
    url = f"https://e.test/p/{token}"
    assert redact_urls_in_text(token) == "[REDACTED]"
    assert mask_urls_for_display(token) == "[REDACTED]"
    assert redact_urls_in_text(f"logged {token} here") == "logged [REDACTED] here"
    assert redact_url(url) == "https://e.test/[REDACTED]"
    assert redact_url(f"https://e.test/p#{token}", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    assert redact_url(f"https://[bad/p/{token}") == "https://[bad/[REDACTED]"
    assert redact_urls_in_text(url) == "[REDACTED]"
    assert mask_urls_for_display(url) == "[REDACTED]"
    html = f'<a href="{escape(url, quote=True)}">link</a>'
    extracted = extract(html.encode(), "text/html", url=_SOURCE.raw)
    assert extracted.markdown == "[link]([REDACTED])"
    assert [str(link) for link in extracted.links] == ["https://e.test/[REDACTED]"]


def test_benign_json_and_html_envelope_exact_idempotence():
    """Quiet rows: JSON and opening-tag HTML envelopes keep exact bytes and idempotence."""
    json_line = '{"error":"cannot reach https://h/?token=SECVAL7"}'
    expected_json = '{"error":"cannot reach https://h/?token=[REDACTED]"}'
    assert redact_urls_in_text(json_line) == expected_json
    assert redact_urls_in_text(expected_json) == expected_json
    html_open = '<a href="https://e.test/p?token=[REDACTED]">'
    assert redact_urls_in_text(html_open) == html_open
    assert mask_urls_for_display(html_open) == html_open


def test_stored_readmission_round_trips_malformed_and_masked_urls_unchanged():
    """Kills mutant: to_dict/from_wire re-canonicalizing a stored URL into a leak (#2386)."""
    for query in ("x%card_number=SECVAL7", "token=SECVAL7"):
        normalized = NormalizedUrl(f"https://e.test/p?{query}", policy=_POLICY)
        link = DiscoveredLink(
            url=normalized.raw,
            normalized_url=normalized,
            text="x",
            rel=[],
            source_url=_SOURCE,
            host="e.test",
            is_same_host=True,
        )
        restored = from_wire(type(link), to_dict(link), policy=_POLICY)
        assert restored.normalized_url.raw == normalized.raw
        assert restored == link
