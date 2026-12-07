"""Sitemap locs: urlset locs and sitemapindex child sitemaps as their own list."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import crawlutron_extract.sitemap as sitemap
from crawlutron_extract import ExtractLimits, extract_sitemap_locs
from safe_url import HostPolicy, NormalizedUrl
from safe_url.safe_regex import DEFAULT_MATCH_TIMEOUT_SECONDS, BoundedPattern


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
    n = 50_000
    limits = ExtractLimits(max_links=n)
    parts = ["<urlset>"]
    for i in range(n):
        parts.append(f"<url><loc>http://example.com/{i}</loc></url>")
    parts.append("</urlset>")
    locs, _ = extract_sitemap_locs("".join(parts), limits=limits)
    assert len(locs) == n
    assert [str(loc) for loc in locs[:3]] == [
        "http://example.com/0",
        "http://example.com/1",
        "http://example.com/2",
    ]


#: Loc counts for the doubling row: 400 and 800, both under the default ``max_links``.
#: Each loc is one budgeted sub, so 3_000/6_000 put 9_003 on the 0.5 s hinge and redded.
_LOCS = 400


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
    monkeypatch: pytest.MonkeyPatch, locs: int = _LOCS, *, rescans: bool = False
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
    """Doubling the loc count doubles the admissions and the resolved sets alike:
    every loc is admitted exactly once, so a rescan of already-seen output (the
    quadratic mutant) admits more than one per loc. No seconds are measured.
    """
    _assert_one_admission_per_loc(_LOCS, _doubling(monkeypatch))


def test_a_rescan_admitting_each_loc_twice_reds_the_doubling_counts(monkeypatch):
    """Mutation: one extra admission per loc is the defect the doubling row sees."""
    with pytest.raises(AssertionError, match="one admission per loc"):
        _assert_one_admission_per_loc(_LOCS, _doubling(monkeypatch, rescans=True))


def test_the_doubling_property_holds_at_the_smallest_loc_counts(monkeypatch):
    """The smallest doubling is still a doubling, so no scale is load-bearing."""
    _assert_one_admission_per_loc(1, _doubling(monkeypatch, 1))


class _BudgetedSub:
    """Delegating ``_WHITESPACE_RE`` double that counts each budgeted call it pays."""

    def __init__(self, pattern: BoundedPattern) -> None:
        self._pattern = pattern
        self.calls = 0

    def sub(self, replacement: str, text: str, *, timeout: float = DEFAULT_MATCH_TIMEOUT_SECONDS) -> str:
        self.calls += 1
        return self._pattern.sub(replacement, text, timeout=timeout)


def test_each_doubling_document_pays_one_budgeted_call_per_loc(monkeypatch):
    """A wall-clock budget is paid per call, so a document may buy at most one call
    per loc: 3_000/6_000 bought 9_003 stands on the 0.5 s hinge, which is a clock
    verdict under load and not a linearity one.
    """
    counter = _BudgetedSub(sitemap._WHITESPACE_RE)
    monkeypatch.setattr(sitemap, "_WHITESPACE_RE", counter)
    scans = 0
    original = sitemap.match_bounded

    def counting_scans(
        compiled: BoundedPattern,
        *args: object,
        op: str = "search",
        timeout: float = DEFAULT_MATCH_TIMEOUT_SECONDS,
        **kwargs: object,
    ) -> object:
        nonlocal scans
        scans += 1
        return original(compiled, *args, op=op, timeout=timeout, **kwargs)

    monkeypatch.setattr(sitemap, "match_bounded", counting_scans)
    cap = ExtractLimits().max_links
    for size in (_LOCS, _LOCS * 2):
        counter.calls = 0
        scans = 0
        # The cap is raised to ``size`` so the row measures per-loc cost, not truncation.
        _, children = extract_sitemap_locs(_sitemap_index(size), limits=ExtractLimits(max_links=size))
        budgeted = counter.calls + scans
        assert budgeted == size + 3, f"{size} locs: {budgeted} budgeted calls"
        assert budgeted <= cap, f"{size} locs: {budgeted} budgeted calls against the cap {cap}"
        assert len(children) == size, f"{size} locs: {len(children)} returned"


def test_doubled_input_keeps_the_same_leading_and_trailing_locs():
    """Structural equality at both sizes: the first and last resolved locs are the
    same URLs regardless of how many are between them."""

    def build(count: int) -> str:
        return (
            "<urlset>"
            + "".join(f"<url><loc>http://example.com/{i}</loc></url>" for i in range(count))
            + "</urlset>"
        )

    small, _ = extract_sitemap_locs(build(500), limits=ExtractLimits(max_links=6_000))
    large, _ = extract_sitemap_locs(build(1_000), limits=ExtractLimits(max_links=6_000))

    assert [str(loc) for loc in small[:2]] == [str(loc) for loc in large[:2]]
    assert str(small[-1]) == "http://example.com/499"
    assert str(large[-1]) == "http://example.com/999"
