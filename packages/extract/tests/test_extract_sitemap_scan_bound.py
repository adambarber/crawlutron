"""Sitemap tag scanning is linear: a long run of candidate starts cannot exhaust the match budget."""

from __future__ import annotations

import pytest

from crawlutron_extract import extract_sitemap_locs

#: Candidate starts whose per-start rescan of a run with no ``>`` blows the door's budget.
_STARTS = 40_000


@pytest.mark.parametrize("token", ["<sitemap ", "<loc"])
def test_many_candidates_do_not_exhaust_the_match_budget(token):
    """Two tag bodies and nothing else: a linear scan answers, a quadratic one times out."""
    assert extract_sitemap_locs(token * _STARTS) == ([], [])


def test_a_real_sitemap_after_many_candidates_is_still_found():
    """The linear scan is not a give-up: the one genuine child sitemap at the end still resolves."""
    body = "<sitemap " * _STARTS + "<sitemap><loc>http://example.com/s.xml</loc></sitemap>"
    page, child = extract_sitemap_locs(body)
    assert [str(url) for url in child] == ["http://example.com/s.xml"]
    assert page == []


def test_a_raw_angle_bracket_ends_a_tag_body():
    """``<`` inside a start tag is invalid XML, so the body stops there and no sitemap opens.

    The loc that follows is therefore a page loc, not a child sitemap.
    """
    body = "<sitemap " + "a" * 4_000 + "<>" + "<loc>http://example.com/x</loc>"
    page, child = extract_sitemap_locs(body)
    assert [str(url) for url in page] == ["http://example.com/x"]
    assert child == []


@pytest.mark.parametrize(
    ("xml", "page", "child"),
    [
        ("<sitemap><loc>http://example.com/s.xml</loc></sitemap>", [], ["http://example.com/s.xml"]),
        ("<SITEMAP><loc>http://example.com/s.xml</loc></SITEMAP>", [], ["http://example.com/s.xml"]),
        (
            '<sitemap index="1"><loc>http://example.com/s.xml</loc></sitemap>',
            [],
            ["http://example.com/s.xml"],
        ),
        ("< sitemap><loc>http://example.com/a</loc></ sitemap>", ["http://example.com/a"], []),
        ("<sitemap", [], []),
    ],
)
def test_tag_recognition_parity(xml, page, child):
    """Case, attributes and the odd spellings keep the classification they had before."""
    got_page, got_child = extract_sitemap_locs(xml)
    assert [str(url) for url in got_page] == page
    assert [str(url) for url in got_child] == child
