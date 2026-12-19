"""HTML metadata parity: JSON-LD, og/twitter, favicon, canonical, lang, hreflang, base."""

from __future__ import annotations

from html import escape

import pytest

from crawlutron_extract import Quality, extract
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_url
from tests._nested_secret_fixtures import (
    MALFORMED_QUIET_QUERIES,
    MALFORMED_SECRET_QUERIES,
    NESTED_SECRET_SHAPES,
    PUNCTUATION_LEAK_CASES,
    QUIET_CANONICAL_QUERY,
    QUIET_QUERIES,
    punctuation_leak_queries,
)


def test_json_ld_single_extracted():
    """One application/ld+json block is captured as json_ld."""
    html = b'<script type="application/ld+json">{"@type":"Article","headline":"Hi"}</script>'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["json_ld"] == '{"@type":"Article","headline":"Hi"}'


def test_json_ld_multiple_joined():
    """Multiple JSON-LD blocks are joined deterministically."""
    html = (
        b'<script type="application/ld+json">{"@type":"Article"}</script>'
        b'<script type="application/ld+json">{"@type":"Organization"}</script>'
    )
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["json_ld"] == '{"@type":"Article"}\n{"@type":"Organization"}'


def test_json_ld_malformed_skipped():
    """Malformed JSON-LD is skipped, never raises."""
    html = b'<script type="application/ld+json">not json</script>'
    result = extract(html, "text/html", url="https://example.com/")
    assert "json_ld" not in result.metadata


def test_json_ld_scalar_root_skipped():
    """A JSON-LD block whose root is not dict/list is skipped (shape enforced)."""
    html = b'<script type="application/ld+json">"just a string"</script>'
    result = extract(html, "text/html", url="https://example.com/")
    assert "json_ld" not in result.metadata


def test_json_ld_wrong_type_skipped():
    """A script without the ld+json type is not JSON-LD."""
    html = b'<script type="application/javascript">{"x":1}</script>'
    result = extract(html, "text/html", url="https://example.com/")
    assert "json_ld" not in result.metadata


def test_twitter_card_mapped():
    """twitter:* meta tags map to core PageMetadata names."""
    html = (
        b'<meta name="twitter:card" content="summary">'
        b'<meta name="twitter:image" content="https://example.com/img.jpg">'
    )
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["twitter_card"] == "summary"
    assert result.metadata["twitter_image"] == "https://example.com/img.jpg"


def test_og_image_mapped():
    """og:image maps to core PageMetadata name."""
    html = b'<meta property="og:image" content="https://example.com/og.jpg">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["og_image"] == "https://example.com/og.jpg"


def test_favicon_from_link_icon():
    """link rel=icon yields favicon, resolved against document URL."""
    html = b'<link rel="icon" href="/favicon.ico">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["favicon"] == "https://example.com/favicon.ico"


def test_favicon_from_link_shortcut():
    """link rel=shortcut icon yields favicon."""
    html = b'<link rel="shortcut icon" href="https://cdn.example.com/f.ico">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["favicon"] == "https://cdn.example.com/f.ico"


def test_canonical_from_link():
    """link rel=canonical yields canonical_url, resolved against document URL."""
    html = b'<link rel="canonical" href="/page">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["canonical_url"] == "https://example.com/page"


def test_canonical_first_wins():
    """Two canonical links: the first is kept (core precedence)."""
    html = b'<link rel="canonical" href="/first"><link rel="canonical" href="/second">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["canonical_url"] == "https://example.com/first"


def test_language_html_lang_precedence():
    """<html lang> wins over <meta name=lang>."""
    html = b'<html lang="fr"><meta name="lang" content="en"></html>'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["language"] == "fr"


def test_language_from_meta_lang_fallback():
    """<meta name=lang> is used when there is no <html lang>."""
    html = b'<meta name="lang" content="en">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["language"] == "en"


def test_hreflang_stored():
    """link hreflang is captured."""
    html = b'<link rel="alternate" hreflang="es" href="/es/">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["hreflang"] == "es"


def test_base_resolves_canonical():
    """<base href> changes the resolution base for canonical URLs."""
    html = b'<base href="https://other.com/"><link rel="canonical" href="/page">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["canonical_url"] == "https://other.com/page"


def test_base_resolves_favicon():
    """<base href> changes the resolution base for favicon URLs."""
    html = b'<base href="https://other.com/"><link rel="icon" href="f.ico">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["favicon"] == "https://other.com/f.ico"


def test_base_resolves_links():
    """<base href> changes the resolution base for admitted links."""
    html = b'<base href="https://other.com/"><a href="/page">Link</a>'
    result = extract(html, "text/html", url="https://example.com/")
    assert len(result.links) == 1
    link = result.links[0]
    assert str(link) == "https://other.com/page"


def test_description_and_title_from_meta():
    """<meta name=description> and <title> are captured."""
    html = b'<title>Page Title</title><meta name="description" content="A page">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["title"] == "Page Title"
    assert result.metadata["description"] == "A page"


def test_quality_medium_with_metadata():
    """Metadata-only pages still reach MEDIUM when body text present."""
    html = b'<p>body text</p><meta name="description" content="A page">'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.quality == Quality.MEDIUM


def test_a_metadata_url_query_credential_is_masked_at_collection_time():
    """Canonical, icon and og:url are caller-visible URLs, so they take the redaction door (#1951)."""
    html = (
        b'<html><head><base href="https://e.test/sub/">'
        b'<link rel="canonical" href="/x?access_token=TOK">'
        b'<link rel="icon" href="/f.ico?sig=SIG">'
        b'<meta property="og:url" content="https://e.test/o?token=TOK2">'
        b"</head><body>hi</body></html>"
    )
    metadata = extract(html, "text/html", url="https://e.test/page").metadata
    assert metadata["canonical_url"] == "https://e.test/x?access_token=[REDACTED]"
    assert metadata["favicon"] == "https://e.test/f.ico?sig=[REDACTED]"
    assert metadata["og_url"] == "https://e.test/o?token=[REDACTED]"


def test_a_benign_metadata_url_survives_verbatim():
    """Quiet row: an ordinary canonical link keeps its exact bytes (#1951)."""
    html = b'<html><head><link rel="canonical" href="/x?zipcode=90210"></head><body>hi</body></html>'
    result = extract(html, "text/html", url="https://e.test/page")
    assert result.metadata["canonical_url"] == "https://e.test/x?zipcode=90210"


def _metadata_with_query(query):
    """Metadata for a page whose canonical and og:url both carry ``query``."""
    escaped = escape(query, quote=True)
    html = (
        f'<html><head><link rel="canonical" href="/p?{escaped}">'
        f'<meta property="og:url" content="https://e.test/p?{escaped}">'
        "</head><body>hi</body></html>"
    ).encode()
    return extract(html, "text/html", url="https://e.test/page").metadata


def _expected_metadata_urls(query: str) -> tuple[str, str]:
    """Exact canonical (resolved then masked) and og:url (masked) metadata strings."""
    raw = f"https://e.test/p?{query}"
    canonical = redact_url(
        NormalizedUrl(raw, policy=HostPolicy.unrestricted()).raw,
        keep_fragment=True,
        sink=NameSink.CALLER_VISIBLE,
    )
    og = redact_url(raw, keep_fragment=True, sink=NameSink.CALLER_VISIBLE)
    return canonical, og


def _assert_metadata_exact(query: str, context: object = None) -> None:
    """Assert both metadata URL projections equal their exact expected strings."""
    metadata = _metadata_with_query(query)
    assert (metadata["canonical_url"], metadata["og_url"]) == _expected_metadata_urls(query), context or query


@pytest.mark.parametrize(("query", "expected"), NESTED_SECRET_SHAPES)
def test_canonical_and_og_url_mask_nested_secret_pairs(query, expected):
    """Kills mutant: metadata caller-visible projection keeping an embedded secret pair."""
    metadata = _metadata_with_query(query)
    canonical_expected = "https://e.test/p?[REDACTED]" if query == "x%3Dtoken%3Dabc" else expected
    assert metadata["canonical_url"] == canonical_expected
    assert metadata["og_url"] == expected
    assert "abc" not in metadata["canonical_url"] and "abc" not in metadata["og_url"]


@pytest.mark.parametrize("query", ["x%3Fmode%3Dgrid=1", "x%253Ffoo%253Dbar=1"])
def test_encoded_non_secret_metadata_names_survive_verbatim(query):
    """Quiet row: encoded non-secret pairs in metadata query names stay untouched."""
    metadata = _metadata_with_query(query)
    assert metadata["canonical_url"] == f"https://e.test/p?{query}"
    assert metadata["og_url"] == f"https://e.test/p?{query}"


def test_a_canonical_without_a_document_url_is_dropped():
    """No base URL means no resolution: the canonical is refused, not admitted raw."""
    html = b'<link rel="canonical" href="https://e.test/page">'
    result = extract(html, "text/html")
    assert "canonical_url" not in result.metadata


@pytest.mark.parametrize(("prefix", "name"), PUNCTUATION_LEAK_CASES)
def test_canonical_and_og_url_mask_punctuation_prefixed_secret_names(prefix, name):
    """Kills mutant: canonical/og metadata keeping a punctuation-prefixed secret name (#2386)."""
    for query in punctuation_leak_queries(prefix, name):
        _assert_metadata_exact(query, (prefix, name, query))


@pytest.mark.parametrize("query", QUIET_QUERIES)
def test_quiet_punctuation_prefixes_survive_in_metadata(query):
    """Quiet rows: benign slash/colon/matrix prefixes keep their data in metadata."""
    _assert_metadata_exact(query)


@pytest.mark.parametrize("query", MALFORMED_SECRET_QUERIES)
def test_canonical_and_og_url_mask_malformed_percent_secret_names(query):
    """Kills mutant: NormalizedUrl replacement corrupting canonical redaction (#2386)."""
    _assert_metadata_exact(query)


@pytest.mark.parametrize("query", MALFORMED_QUIET_QUERIES)
def test_quiet_malformed_percent_metadata_urls_survive_byte_identical(query):
    """Quiet rows: benign malformed-percent queries keep their encoding in metadata."""
    metadata = _metadata_with_query(query)
    assert metadata["canonical_url"] == f"https://e.test/p?{QUIET_CANONICAL_QUERY[query]}"
    assert metadata["og_url"] == f"https://e.test/p?{query}"
