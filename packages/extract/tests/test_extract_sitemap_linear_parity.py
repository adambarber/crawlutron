"""Extract sitemap scan parity: deterministic linear semantics, no bounded regex."""

from __future__ import annotations

import pytest

from crawlutron_extract import ExtractLimits, extract_sitemap_locs
from safe_url.safe_regex import RegexTimeout
from tests._assertions import install_bounded_door_guard


def _index_body(count: int) -> str:
    return (
        "<sitemapindex>"
        + "".join(f"<sitemap><loc>http://example.com/s{i}.xml</loc></sitemap>" for i in range(count))
        + "</sitemapindex>"
    )


def test_extract_sitemap_never_reaches_the_bounded_regex_door(monkeypatch):
    """20,000 entries scan linearly even when every bounded door entry refuses."""
    calls = install_bounded_door_guard(monkeypatch)
    _, children = extract_sitemap_locs(_index_body(20_000), limits=ExtractLimits(max_links=500))
    assert [child.raw for child in children[:2]] == [
        "http://example.com/s0.xml",
        "http://example.com/s1.xml",
    ]
    assert len(children) == 500
    assert calls == [], f"bounded regex door was called: {calls}"


def test_dtd_or_entity_still_refused_without_bounded_regex(monkeypatch):
    """DTD/entity refusal is the linear declaration scan, not a bounded match."""
    calls = install_bounded_door_guard(monkeypatch)
    assert extract_sitemap_locs('<!DOCTYPE urlset [<!ENTITY x "y"><urlset/>') == ([], [])
    assert extract_sitemap_locs('<?xml version="1.0"?><!ENTITY x "y"><urlset/>') == ([], [])
    assert extract_sitemap_locs("<urlset><url><loc>http://example.com/a</loc></url></urlset>")[0]
    assert calls == [], f"bounded regex door was called: {calls}"


def test_bounded_door_guard_catches_alias_planted_in_real_sibling_module(monkeypatch):
    """The guard scans loaded project modules: an alias in _html_common reds the sitemap door."""
    import crawlutron_extract._html_common as html_common
    import crawlutron_extract.sitemap as sitemap
    import safe_url.safe_regex as safe_regex

    pattern = safe_regex.compile_bounded("<loc>")
    monkeypatch.setitem(vars(html_common), "bounded_door_alias", safe_regex.match_bounded)
    original_resolve = html_common.resolve_or_admit

    def resolve_with_alias(raw, base, policy):
        vars(html_common)["bounded_door_alias"](pattern, raw)
        return original_resolve(raw, base, policy)

    monkeypatch.setattr(sitemap, "resolve_or_admit", resolve_with_alias)
    calls = install_bounded_door_guard(monkeypatch)
    with pytest.raises(RegexTimeout):
        extract_sitemap_locs("<urlset><url><loc>http://example.com/a</loc></url></urlset>")
    assert calls, "planted alias in _html_common stayed green"


def _identities(xml: str) -> tuple[list[str], list[str]]:
    pages, children = extract_sitemap_locs(xml)
    return [page.raw for page in pages], [child.raw for child in children]


def test_attributes_and_quotes_keep_the_retired_regex_verdicts():
    """Attributes are tolerated; a ``>`` inside an attribute ends the tag the old way."""
    assert _identities('<urlset><url><loc id="1">http://example.com/a</loc></url></urlset>') == (
        ["http://example.com/a"],
        [],
    )
    assert _identities('<urlset><url><loc data="a>b">http://example.com/q</loc></url></urlset>') == (
        [],
        [],
    )


def test_namespace_prefix_shapes_match_the_retired_regex_verdicts():
    """``<image:loc>`` is not ``<loc``; ``<sitemap:foo>`` still opens a sitemap."""
    assert _identities("<urlset><url><image:loc>http://example.com/img</image:loc></url></urlset>") == (
        [],
        [],
    )
    assert _identities("<sitemap:foo><loc>http://example.com/child.xml</loc></sitemap:foo>") == (
        [],
        ["http://example.com/child.xml"],
    )


def test_comment_and_cdata_shapes_match_the_retired_regex_verdicts():
    """The literal scanner is XML-naive exactly like the retired regex."""
    assert _identities("<urlset><url><loc><![CDATA[http://example.com/c]]></loc></url></urlset>") == ([], [])
    assert _identities("<urlset><![CDATA[<loc>http://example.com/inside</loc>]]></urlset>") == (
        ["http://example.com/inside"],
        [],
    )
    assert _identities("<urlset><!-- <loc>http://example.com/comment</loc> --></urlset>") == (
        ["http://example.com/comment"],
        [],
    )


def test_whitespace_and_uppercase_shapes_match_the_retired_regex_verdicts():
    """Unicode regex whitespace collapses to a space; uppercase tags still match."""
    assert _identities("<URLSET><URL><LOC>http://example.com/upper</LOC></URL></URLSET>") == (
        ["http://example.com/upper"],
        [],
    )
    assert _identities("<urlset><url><loc>http://example.com/a\u3000b</loc></url></urlset>") == (
        ["http://example.com/a b"],
        [],
    )
    assert _identities("<urlset><url><loc>\u00a0http://example.com/nbsp\u00a0</loc></url></urlset>") == (
        ["http://example.com/nbsp"],
        [],
    )
    assert _identities("<urlset><url><loc>\x1chttp://example.com/edge\x1c</loc></url></urlset>") == (
        ["http://example.com/edge"],
        [],
    )


def test_unicode_case_folded_and_boundary_shapes_match_the_retired_regex_verdicts():
    """Long s and dotted I fold as ``(?i)`` did; ``<sitemapx>`` has no boundary."""
    assert _identities("<\u017fitemap><loc>http://example.com/longs.xml</loc></\u017fitemap>") == (
        [],
        ["http://example.com/longs.xml"],
    )
    assert _identities("<s\u0130temap><loc>http://example.com/dotted.xml</loc></s\u0130temap>") == (
        [],
        ["http://example.com/dotted.xml"],
    )
    assert _identities("<sitemapx><loc>http://example.com/x</loc></sitemapx>") == (
        ["http://example.com/x"],
        [],
    )
    assert _identities('<sitemap\n index="1"><loc>http://example.com/y</loc></sitemap \n >') == (
        [],
        ["http://example.com/y"],
    )


def test_entity_unescape_and_attribute_spelling_match_the_retired_regex_verdicts():
    """Entities decode in an attribute-bearing loc exactly like the old door."""
    assert _identities('<urlset><url><loc a="1">http://example.com/p?b=1&amp;c=2</loc></url></urlset>') == (
        ["http://example.com/p?b=1&c=2"],
        [],
    )


def test_missing_close_and_empty_locs_match_the_retired_regex_verdicts():
    """A loc with no closing tag or an empty body yields nothing."""
    assert _identities("<urlset><loc></loc><loc>   </loc></urlset>") == ([], [])
    assert _identities("<urlset><loc>http://example.com/no-close") == ([], [])


def test_fifty_megabyte_cap_refuses_before_scanning(monkeypatch):
    """The default 50 MB input cap refuses oversized bytes even under the guard."""
    calls = install_bounded_door_guard(monkeypatch)
    limits = ExtractLimits()
    assert limits.max_input_bytes == 50_000_000
    assert extract_sitemap_locs(b"a" * 50_000_001, limits=limits) == ([], [])
    assert calls == []
