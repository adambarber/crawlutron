"""Feed link extraction: linear scanner parity and no bounded-regex door (#2408)."""

from __future__ import annotations

from crawlutron.transport.fetch_policy import _collect_feeds
from tests._assertions import install_bounded_door_guard
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, admitted


def _base():
    return admitted("https://example.com/page", policy=UNRESTRICTED_HOST_POLICY)


def test_collect_feeds_never_reaches_the_bounded_regex_door(monkeypatch):
    """A 20k-link page scans linearly even when the bounded door refuses.

    Named mutant: reintroducing match_bounded/compile_bounded in _collect_feeds
    must be caught by the injected door.
    """
    calls = install_bounded_door_guard(monkeypatch)
    chunk = '<link rel="alternate" type="application/rss+xml" href="/feed.xml">'
    html = chunk * 20_000
    feeds = _collect_feeds(html, _base())
    assert feeds[:2] == ["https://example.com/feed.xml", "https://example.com/feed.xml"]
    assert len(feeds) == 20
    assert calls == [], f"bounded regex door was called: {calls}"


def test_collect_feeds_parity_corpus():
    """Parity corpus for the retired regex scanner.

    Named mutants: dropping casefold breaks mixed-case; dropping quote scan breaks
    quoted href/rel; dropping rel-alternate check admits non-alternate; dropping
    rss/atom check admits plain alternates; dropping cap admits >20.
    """
    base = _base()
    cases: list[tuple[str, str, list[str]]] = [
        (
            "basic",
            '<link rel="alternate" type="application/rss+xml" href="/feed.xml">',
            ["https://example.com/feed.xml"],
        ),
        (
            "single_quote",
            "<link rel='alternate' type='application/atom+xml' href='/a.xml'>",
            ["https://example.com/a.xml"],
        ),
        (
            "mixed_case",
            '<LINK REL="Alternate" TYPE="application/RSS+xml" HREF="/b.xml">',
            ["https://example.com/b.xml"],
        ),
        (
            "attr_order",
            '<link href="/c.xml" type="application/rss+xml" rel="alternate">',
            ["https://example.com/c.xml"],
        ),
        (
            "newline_tab",
            '<link\n\trel="alternate"\n\ttype="application/rss+xml"\n\thref="/n.xml">',
            ["https://example.com/n.xml"],
        ),
        (
            "rel_contains_alternate",
            '<link rel="alternate stylesheet" type="application/rss+xml" href="/h.xml">',
            ["https://example.com/h.xml"],
        ),
        (
            "alternate_substring",
            '<link rel="notalternate" type="application/rss+xml" href="/x.xml">',
            ["https://example.com/x.xml"],
        ),
        (
            "atom_type",
            '<link rel="alternate" type="application/atom+xml" href="/atom">',
            ["https://example.com/atom"],
        ),
        (
            "rss_in_href_only",
            '<link rel="alternate" type="application/rss+xml" href="/rss-feed">',
            ["https://example.com/rss-feed"],
        ),
        (
            "data_href_first",
            '<link rel="alternate" type="application/rss+xml" data-href="/bad.xml" href="/good.xml">',
            ["https://example.com/bad.xml"],
        ),
        (
            "entity_href",
            '<link rel="alternate" type="application/rss+xml" href="/a&amp;b.xml">',
            ["https://example.com/a&amp;b.xml"],
        ),
        (
            "multiple",
            (
                '<link rel="alternate" type="application/rss+xml" href="/1.xml">'
                '<link rel="alternate" type="application/atom+xml" href="/2.xml">'
            ),
            ["https://example.com/1.xml", "https://example.com/2.xml"],
        ),
        ("no_rss_atom", '<link rel="alternate" type="text/html" href="/d.html">', []),
        ("no_alternate", '<link rel="feed" type="application/rss+xml" href="/e.xml">', []),
        ("missing_href", '<link rel="alternate" type="application/rss+xml">', []),
        ("empty_href", '<link rel="alternate" type="application/rss+xml" href="">', []),
        ("malformed_href_no_close", '<link rel="alternate" type="application/rss+xml" href="/f.xml>', []),
        ("unquoted_href", '<link rel="alternate" type="application/rss+xml" href=/g.xml>', []),
        (
            "gt_in_attr_breaks_tag",
            '<link rel="alternate" data-x="a>b" type="application/rss+xml" href="/i.xml">',
            [],
        ),
        ("linkedin_not_link", '<linkedin rel="alternate" type="application/rss+xml" href="/bad.xml">', []),
        (
            "rel_mixed_quotes",
            '<link rel="alternate\' type="application/rss+xml" href="/k.xml">',
            ["https://example.com/k.xml"],
        ),
        ("rel_no_quotes", '<link rel=alternate type="application/rss+xml" href="/x.xml">', []),
        (
            "cross_site_resolves",
            '<link rel="alternate" type="application/rss+xml" href="https://evil.example/feed.xml">',
            ["https://evil.example/feed.xml"],
        ),
    ]
    for name, html, expected in cases:
        assert _collect_feeds(html, base) == expected, name


def test_collect_feeds_caps_at_20():
    """Cap is 20 even when many valid feeds exist.

    Named mutant: removing the cap returns 25.
    """
    base = _base()
    html = "".join(f'<link rel="alternate" type="application/rss+xml" href="/{i}.xml">' for i in range(25))
    feeds = _collect_feeds(html, base)
    assert len(feeds) == 20
    assert feeds[0] == "https://example.com/0.xml"
    assert feeds[-1] == "https://example.com/19.xml"


def test_collect_feeds_malformed_href_swallowed():
    """Malformed/unresolvable hrefs are swallowed; valid siblings remain.

    Named mutant: raising on bad href breaks the scan.
    """
    base = _base()
    html = (
        '<link rel="alternate" type="application/rss+xml" href="http://[::1/">'
        '<link rel="alternate" type="application/rss+xml" href="/ok.xml">'
    )
    # bad URL may resolve to None or be swallowed; either way /ok.xml must survive
    feeds = _collect_feeds(html, base)
    assert feeds[-1] == "https://example.com/ok.xml"
