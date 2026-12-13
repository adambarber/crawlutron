"""Sitemap locs: urlset locs and sitemapindex child sitemaps as their own list."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest

import crawlutron_extract.sitemap as sitemap
from crawlutron_extract import ExtractLimits, extract_sitemap_locs
from safe_url import HostPolicy, NormalizedUrl
from safe_url.safe_regex import DEFAULT_MATCH_TIMEOUT_SECONDS, BoundedPattern

#: The pin counts this module's calls: one whitespace sub per loc plus three scans.
#: Each admitted loc pays two more bounded scans inside ``safe_url``, unwrapped.
_DOCUMENT_SCANS = 3
_MAX_BUDGETED_CALLS = ExtractLimits().max_links
#: Truncation runs after the paying sub, so distinct locs cost at most max_links+1
#: subs; the honest bound is the cap, that one sub, and the three scans.
_TRUNCATION_SUB = 1
_BUDGETED_CALL_CAP = _MAX_BUDGETED_CALLS + _TRUNCATION_SUB + _DOCUMENT_SCANS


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
    """A document at the budgeted-call bound completes, in order, untruncated.

    n = max_links - 3 = 997 locs pays 997 subs plus three scans: the cap's 1_000.
    """
    n = _MAX_BUDGETED_CALLS - _DOCUMENT_SCANS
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
#: Each loc is one budgeted sub, so 3_000/6_000 put 9_006 on the 0.5 s hinge and redded.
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
    ledger: _Ledger,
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
        ledger.reset()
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


def test_doubling_loc_count_doubles_the_admissions_not_their_cost(monkeypatch, budgeted_calls):
    """Doubling the loc count doubles the admissions and the resolved sets alike:
    every loc is admitted exactly once, so a rescan of already-seen output (the
    quadratic mutant) admits more than one per loc. No seconds are measured.
    """
    _assert_one_admission_per_loc(_LOCS, _doubling(monkeypatch, budgeted_calls))


def test_a_rescan_admitting_each_loc_twice_reds_the_doubling_counts(monkeypatch, budgeted_calls):
    """Mutation: one extra admission per loc is the defect the doubling row sees."""
    with pytest.raises(AssertionError, match="one admission per loc"):
        _assert_one_admission_per_loc(
            _RESCAN_LOCS, _doubling(monkeypatch, budgeted_calls, _RESCAN_LOCS, rescans=True)
        )


def test_the_doubling_property_holds_at_the_smallest_loc_counts(monkeypatch, budgeted_calls):
    """The smallest doubling is still a doubling, so no scale is load-bearing."""
    _assert_one_admission_per_loc(1, _doubling(monkeypatch, budgeted_calls, 1))


class _BudgetedSub:
    """Delegating ``_WHITESPACE_RE`` double that counts each budgeted call it pays."""

    def __init__(self, pattern: BoundedPattern, ledger: _Ledger) -> None:
        self._pattern = pattern
        self._ledger = ledger

    def sub(self, replacement: str, text: str, *, timeout: float = DEFAULT_MATCH_TIMEOUT_SECONDS) -> str:
        self._ledger.subs += 1
        return self._pattern.sub(replacement, text, timeout=timeout)


class _Ledger:
    """Budgeted calls one document paid, and the worst any document paid."""

    def __init__(self) -> None:
        self.subs = 0
        self.scans = 0
        self.peak = 0

    @property
    def total(self) -> int:
        return self.subs + self.scans

    def reset(self) -> None:
        """Close the current document and start counting the next one."""
        self.peak = max(self.peak, self.total)
        self.subs = 0
        self.scans = 0

    @property
    def worst(self) -> int:
        return max(self.peak, self.total)

    def assert_within(self, cap: int, *, row: str) -> None:
        """Red when the worst document a row built paid more than ``cap`` calls."""
        assert self.worst <= cap, f"{row}: a document paid {self.worst} budgeted calls against the cap {cap}"


@pytest.fixture(autouse=True)
def budgeted_calls(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Ledger]:
    """Hold every row to the per-document budgeted-call bound.

    See ``_BUDGETED_CALL_CAP``: the cap, one truncation sub, and the scans.
    """
    ledger = _Ledger()
    original = sitemap.match_bounded

    def counting_scans(
        compiled: BoundedPattern,
        *args: object,
        op: str = "search",
        timeout: float = DEFAULT_MATCH_TIMEOUT_SECONDS,
        **kwargs: object,
    ) -> object:
        ledger.scans += 1
        return original(compiled, *args, op=op, timeout=timeout, **kwargs)

    monkeypatch.setattr(sitemap, "_WHITESPACE_RE", _BudgetedSub(sitemap._WHITESPACE_RE, ledger))
    monkeypatch.setattr(sitemap, "match_bounded", counting_scans)
    try:
        yield ledger
    finally:
        # Teardown, not the test body: a green row cannot pass by not asking.
        ledger.assert_within(_BUDGETED_CALL_CAP, row=request.node.name)


def test_each_doubling_document_pays_one_budgeted_call_per_loc(monkeypatch, budgeted_calls):
    """A budgeted call is a wall-clock budget, so a document may buy at most one
    per loc: the module-level pin holds every row to the cap that governs it.
    """
    cap = _MAX_BUDGETED_CALLS
    for size in (_LOCS, _LOCS * 2):
        budgeted_calls.reset()
        # The cap is raised to ``size`` so the row measures per-loc cost, not truncation.
        _, children = extract_sitemap_locs(_sitemap_index(size), limits=ExtractLimits(max_links=size))
        budgeted = budgeted_calls.total
        assert budgeted == size + _DOCUMENT_SCANS, f"{size} locs: {budgeted} budgeted calls"
        assert budgeted <= cap, f"{size} locs: {budgeted} budgeted calls against the cap {cap}"
        assert len(children) == size, f"{size} locs: {len(children)} returned"


def test_the_budgeted_call_ledger_reds_exactly_one_call_over_the_cap(budgeted_calls):
    """Ledger-shape probe: ``assert_within`` reds exactly one call past the cap.

    It pokes the ledger directly instead of building a document.
    """
    budgeted_calls.subs = _BUDGETED_CALL_CAP
    budgeted_calls.assert_within(_BUDGETED_CALL_CAP, row="at the cap")
    budgeted_calls.subs = _BUDGETED_CALL_CAP + 1
    with pytest.raises(AssertionError, match="budgeted calls against the cap"):
        budgeted_calls.assert_within(_BUDGETED_CALL_CAP, row="one over")
    budgeted_calls.subs = 0


def test_a_document_over_the_cap_pays_one_truncation_sub_within_the_bound(budgeted_calls):
    """A loc that trips the truncation still paid its sub, so the bound is cap+1.

    The row truncates; its body asserts the exact count, and the pin must hold it.
    """
    budgeted_calls.reset()
    _, children = extract_sitemap_locs(_sitemap_index(_MAX_BUDGETED_CALLS + 1))
    assert len(children) == _MAX_BUDGETED_CALLS
    assert budgeted_calls.total == _BUDGETED_CALL_CAP


def test_doubled_input_keeps_the_same_leading_and_trailing_locs(budgeted_calls):
    """Structural equality at both sizes: the first and last resolved locs are the
    same URLs regardless of how many are between them."""

    def build(count: int) -> str:
        return (
            "<urlset>"
            + "".join(f"<url><loc>http://example.com/{i}</loc></url>" for i in range(count))
            + "</urlset>"
        )

    budgeted_calls.reset()
    small, _ = extract_sitemap_locs(build(_LOCS))
    budgeted_calls.reset()
    large, _ = extract_sitemap_locs(build(_LOCS * 2))

    assert [str(loc) for loc in small[:2]] == [str(loc) for loc in large[:2]]
    assert str(small[-1]) == "http://example.com/399"
    assert str(large[-1]) == "http://example.com/799"
