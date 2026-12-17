"""Sitemap locs: urlset locs and sitemapindex child sitemaps as their own list."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import crawlutron_extract.sitemap as sitemap
from crawlutron_extract import ExtractLimits, extract_sitemap_locs
from safe_url import HostPolicy, NormalizedUrl


def test_flat_urlset():
    xml = (
        "<urlset><url><loc>http://example.com/a</loc></url>"
        "<url><loc>http://example.com/b</loc></url></urlset>"
    )
    locs, sitemaps = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a", "http://example.com/b"]
    assert [str(sitemap) for sitemap in sitemaps] == []


def test_sitemapindex_children_are_their_own_list():
    xml = (
        "<sitemapindex><sitemap><loc>http://example.com/s2.xml</loc></sitemap>"
        "<sitemap><loc>http://example.com/s3.xml</loc></sitemap></sitemapindex>"
    )
    locs, sitemaps = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == []
    assert [str(sitemap) for sitemap in sitemaps] == [
        "http://example.com/s2.xml",
        "http://example.com/s3.xml",
    ]


def test_mixed_urlset_and_sitemapindex():
    xml = (
        "<sitemapindex><sitemap><loc>http://example.com/s2.xml</loc></sitemap></sitemapindex>"
        "<urlset><url><loc>http://example.com/a</loc></url></urlset>"
    )
    locs, sitemaps = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a"]
    assert [str(sitemap) for sitemap in sitemaps] == ["http://example.com/s2.xml"]


def test_loc_whitespace_and_newlines_stripped():
    xml = "<urlset><url><loc>  http://example.com/a \n</loc></url></urlset>"
    locs, _ = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a"]


def test_a_whitespace_only_loc_contributes_nothing():
    """Sitemaps in the wild emit empty locs: a loc that normalizes to "" is skipped.

    Pins behaviour rather than a lone line: dropping the skip changes no result,
    because an empty string is refused by the URL door either way.
    """
    xml = (
        "<urlset><url><loc> \n\t </loc></url>"
        "<url><loc>http://example.com/a</loc></url>"
        "<url><loc></loc></url></urlset>"
    )
    locs, sitemaps = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a"]
    assert sitemaps == []


def test_a_repeated_loc_is_admitted_once():
    """Dedupe by admitted URL: a sitemap that lists a URL twice yields it once."""
    xml = (
        "<urlset><url><loc>http://example.com/a</loc></url>"
        "<url><loc>http://example.com/a</loc></url>"
        "<url><loc>http://example.com/b</loc></url></urlset>"
    )
    locs, _ = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a", "http://example.com/b"]


def test_dtd_declared_document_refused():
    xml = '<!DOCTYPE urlset [<!ENTITY x "y">]><urlset><url><loc>http://example.com/a</loc></url></urlset>'
    assert extract_sitemap_locs(xml) == ([], [])


def test_entity_declared_document_refused():
    xml = '<?xml version="1.0"?><!ENTITY x "y"><urlset><url><loc>http://example.com/a</loc></url></urlset>'
    assert extract_sitemap_locs(xml) == ([], [])


def test_relative_loc_refused_without_base():
    assert extract_sitemap_locs("<urlset><url><loc>/a</loc></url></urlset>") == ([], [])


def test_javascript_loc_refused():
    assert extract_sitemap_locs("<urlset><url><loc>javascript:alert(1)</loc></url></urlset>") == ([], [])


#: One loc, one identity: a literal ``&`` and every XML entity spelling of it name
#: the same page, which is the identity the transport walk's own unescape yields.
_QUERY_IDENTITY = "http://example.com/p?b=1&c=2"


def _page_identities(xml: str) -> list[str]:
    """The admitted page locs one document yields, in first-seen order."""
    locs, _ = extract_sitemap_locs(xml)
    return [loc.raw for loc in locs]


def test_an_ampersand_entity_in_a_loc_names_the_page_the_crawl_path_names():
    """Mutation: deleting the unescape before the whitespace sub reds this.

    The mutant admits ``p?amp%3Bc=2&b=1``, an identity the transport walk never
    returns for the same document, so one page is keyed as two.
    """
    xml = "<urlset><url><loc>http://example.com/p?b=1&amp;c=2</loc></url></urlset>"
    assert _page_identities(xml) == [_QUERY_IDENTITY]


def test_a_numeric_ampersand_reference_names_the_same_page():
    """A numeric reference is the shape a bare ``&amp;`` row cannot see.

    Mutation: without the unescape ``&#38;`` admits ``p?b=1``, because the ``#``
    opens a fragment and ``c=2`` is dropped from the identity entirely.
    """
    for entity in ("&#38;", "&#x26;"):
        xml = f"<urlset><url><loc>http://example.com/p?b=1{entity}c=2</loc></url></urlset>"
        assert _page_identities(xml) == [_QUERY_IDENTITY], entity


def test_two_spellings_of_one_loc_are_one_page():
    """Mutation: deleting the unescape reds this; the two spellings stay two entries."""
    xml = (
        "<urlset><url><loc>http://example.com/p?b=1&amp;c=2</loc></url>"
        "<url><loc>http://example.com/p?b=1&c=2</loc></url></urlset>"
    )
    assert _page_identities(xml) == [_QUERY_IDENTITY]


def test_a_child_sitemap_loc_entity_names_the_same_child():
    """The child list is the same door: a ``<sitemap>`` loc decodes like a page loc.

    Mutation: deleting the unescape reds this; the child admits ``s2.xml?a=1&amp%3Bb=2``.
    """
    xml = "<sitemapindex><sitemap><loc>http://example.com/s2.xml?a=1&amp;b=2</loc></sitemap></sitemapindex>"
    _, children = extract_sitemap_locs(xml)
    assert [child.raw for child in children] == ["http://example.com/s2.xml?a=1&b=2"]


def test_a_malformed_reference_in_a_loc_is_left_literal():
    """Deleting the unescape KEEPS this green: `&b` is not a reference to decode.

    The quiet arm for the malformed shape, so the row states what it does not see.
    """
    xml = "<urlset><url><loc>http://example.com/p?a=1&b=2</loc></url></urlset>"
    assert _page_identities(xml) == ["http://example.com/p?a=1&b=2"]


def test_a_terminator_less_legacy_name_still_decodes():
    """Mutation: a strict ``;&``-only decoder reds this; ``&copy`` keeps its name.

    `html.unescape` follows the HTML rules, where a legacy name without ``;`` is still a
    reference, so the transport door and this door agree on the same query.
    """
    xml = "<urlset><url><loc>http://example.com/p?a=1&copy=2</loc></url></urlset>"
    assert _page_identities(xml) == ["http://example.com/p?a=1%C2%A9%3D2"]


def test_deduped_and_capped():
    xml = (
        "<urlset>" + "".join(f"<url><loc>http://example.com/{i}</loc></url>" for i in range(5)) + "</urlset>"
    )
    locs, _ = extract_sitemap_locs(xml, limits=ExtractLimits(max_links=2))
    assert len(locs) == 2


def test_empty_xml_returns_empty():
    assert extract_sitemap_locs("") == ([], [])


def test_loc_inside_sitemap_goes_to_sitemap_locs():
    xml = (
        "<sitemapindex><sitemap><loc>http://example.com/s2.xml</loc></sitemap>"
        "<urlset><url><loc>http://example.com/a</loc></url></urlset>"
    )
    locs, sitemaps = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a"]
    assert [str(sitemap) for sitemap in sitemaps] == ["http://example.com/s2.xml"]


def test_loc_after_sitemap_close_goes_to_page_locs():
    xml = (
        "<sitemap><loc>http://example.com/s2.xml</loc></sitemap>"
        "<urlset><url><loc>http://example.com/a</loc></url></urlset>"
    )
    locs, sitemaps = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a"]
    assert [str(sitemap) for sitemap in sitemaps] == ["http://example.com/s2.xml"]


def test_deeply_nested_sitemap_tracks_depth():
    xml = (
        "<sitemap><sitemap><loc>http://example.com/deep.xml</loc></sitemap>"
        "<loc>http://example.com/mid.xml</loc></sitemap>"
        "<urlset><url><loc>http://example.com/a</loc></url></urlset>"
    )
    locs, sitemaps = extract_sitemap_locs(xml)
    assert [str(loc) for loc in locs] == ["http://example.com/a"]
    assert [str(sitemap) for sitemap in sitemaps] == [
        "http://example.com/deep.xml",
        "http://example.com/mid.xml",
    ]


def test_max_input_bytes_refuses_oversized_input():
    limits = ExtractLimits(max_input_bytes=10)
    xml = b"<urlset><url><loc>http://example.com/a</loc></url></urlset>"
    assert extract_sitemap_locs(xml, limits=limits) == ([], [])


def test_input_within_limit_still_parsed():
    limits = ExtractLimits(max_input_bytes=10_000)
    xml = "<urlset><url><loc>http://example.com/a</loc></url></urlset>"
    locs, _ = extract_sitemap_locs(xml, limits=limits)
    assert [str(loc) for loc in locs] == ["http://example.com/a"]


def test_bytes_input_within_the_limit_is_decoded_and_parsed():
    """The documented ``bytes | str`` door parses bytes, not only refuses them."""
    xml = b"<sitemapindex><sitemap><loc>http://example.com/s2.xml</loc></sitemap></sitemapindex>"
    locs, sitemaps = extract_sitemap_locs(xml, limits=ExtractLimits(max_input_bytes=10_000))
    assert locs == []
    assert [str(sitemap) for sitemap in sitemaps] == ["http://example.com/s2.xml"]


def test_str_input_over_the_limit_is_refused():
    """The byte ceiling applies to str input too, not only to the bytes branch."""
    limits = ExtractLimits(max_input_bytes=10)
    xml = "<urlset><url><loc>http://example.com/a</loc></url></urlset>"
    assert extract_sitemap_locs(xml, limits=limits) == ([], [])


def test_large_input_completes_and_is_correct():
    """A document at max_links completes, in order, untruncated."""
    n = ExtractLimits().max_links
    parts = ["<urlset>"]
    for i in range(n):
        parts.append(f"<url><loc>http://example.com/{i}</loc></url>")
    parts.append("</urlset>")
    locs, _ = extract_sitemap_locs("".join(parts))
    assert len(locs) == n
    assert [str(loc) for loc in locs[:3]] == [
        "http://example.com/0",
        "http://example.com/1",
        "http://example.com/2",
    ]
    assert str(locs[-1]) == f"http://example.com/{n - 1}"


#: Loc counts for the doubling rows: 400 and 800, inside the default ``max_links``.
_LOCS = 400
#: A rescan replays every admission, doubling ``resolve_or_admit`` passes the ledger
#: does not count; the base is halved only to keep its wall cost beside the doublers.
_RESCAN_LOCS = _LOCS // 2


@dataclass(frozen=True)
class _Document:
    """What one document cost the door: admissions paid and children returned."""

    paid: int
    returned: int


def _sitemap_index(count: int) -> str:
    """One ``sitemapindex`` body holding ``count`` child sitemaps."""
    parts = ["<sitemapindex>"]
    for i in range(count):
        parts.append(f"<sitemap><loc>http://example.com/s{i}.xml</loc></sitemap>")
    parts.append("</sitemapindex>")
    return "".join(parts)


def _doubling(
    monkeypatch: pytest.MonkeyPatch,
    locs: int = _LOCS,
    *,
    rescans: bool = False,
) -> tuple[_Document, _Document]:
    """Admissions and children for a ``locs`` document and its double.

    ``rescans`` replays every successful admission, the way a rescan of
    already-seen output does; the honest door admits each loc once.
    """
    paid: list[int] = []
    original = sitemap.resolve_or_admit

    def counting(raw: str, base: NormalizedUrl | None, policy: HostPolicy) -> NormalizedUrl | None:
        first = original(raw, base, policy)
        paid.append(1)
        if rescans and first is not None:
            original(raw, base, policy)
            paid.append(1)
        return first

    monkeypatch.setattr(sitemap, "resolve_or_admit", counting)
    documents: list[_Document] = []
    for size in (locs, locs * 2):
        del paid[:]
        _, children = extract_sitemap_locs(_sitemap_index(size))
        documents.append(_Document(paid=len(paid), returned=len(children)))
    return documents[0], documents[1]


def _assert_one_admission_per_loc(locs: int, documents: tuple[_Document, _Document]) -> None:
    """Every loc is admitted exactly once, and the returned set doubles with it."""
    small, large = documents
    assert small.returned == locs and large.returned == locs * 2, (
        f"returned {small.returned} and {large.returned}, want {locs} and {locs * 2}"
    )
    assert small.paid == small.returned, f"one admission per loc expected, saw {small.paid}"
    assert large.paid == large.returned, f"one admission per loc expected, saw {large.paid}"
    assert large.paid == 2 * small.paid


def test_doubling_loc_count_doubles_the_admissions_not_their_cost(monkeypatch):
    """Doubling loc count doubles admissions and resolved sets: one per loc."""
    _assert_one_admission_per_loc(_LOCS, _doubling(monkeypatch))


def test_a_rescan_admitting_each_loc_twice_reds_the_doubling_counts(monkeypatch):
    """Mutation: one extra admission per loc is the defect the doubling row sees."""
    with pytest.raises(AssertionError, match="one admission per loc"):
        _assert_one_admission_per_loc(_RESCAN_LOCS, _doubling(monkeypatch, _RESCAN_LOCS, rescans=True))


def test_the_doubling_property_holds_at_the_smallest_loc_counts(monkeypatch):
    """The smallest doubling is still a doubling, so no scale is load-bearing."""
    _assert_one_admission_per_loc(1, _doubling(monkeypatch, 1))


def test_a_document_over_the_cap_truncates_to_max_links():
    """A document past max_links returns exactly the cap, in order."""
    limit = ExtractLimits().max_links
    _, children = extract_sitemap_locs(_sitemap_index(limit + 1))
    assert len(children) == limit


def test_doubled_input_keeps_the_same_leading_and_trailing_locs():
    """Structural equality at both sizes: first and last resolved locs are stable."""

    def build(count: int) -> str:
        return (
            "<urlset>"
            + "".join(f"<url><loc>http://example.com/{i}</loc></url>" for i in range(count))
            + "</urlset>"
        )

    small, _ = extract_sitemap_locs(build(_LOCS))
    large, _ = extract_sitemap_locs(build(_LOCS * 2))

    assert [str(loc) for loc in small[:2]] == [str(loc) for loc in large[:2]]
    assert str(small[-1]) == "http://example.com/399"
    assert str(large[-1]) == "http://example.com/799"
