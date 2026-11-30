"""Hostile-corpus tests for post-fetch discovery over the DOM caps.

Links/pagination fall back to uncapped raw-html parsing when truncated; normal
pages still parse exactly once. Kills the truncation-fallback-removed mutant."""

from crawlutron.extraction.discovery import extract_post_fetch_discovery
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical


def _count_parse_html_tree(monkeypatch):
    """Monkeypatch parse_html_tree to count invocations; return the counter."""
    import crawlutron.extraction.discovery as disc

    counts = {"parse_html_tree": 0}
    real_pht = disc.parse_html_tree

    def counting_pht(html, *a, **k):
        counts["parse_html_tree"] += 1
        return real_pht(html, *a, **k)

    monkeypatch.setattr(disc, "parse_html_tree", counting_pht)
    return counts


def test_discovery_over_max_dom_nodes_uncapped_fallback(monkeypatch):
    """55,000 <a> exceed max_dom_nodes=50,000: uncapped fallback finds every link.

    Kills the mutant: remove the truncation fallback (always pass the bounded
    tree) -> links collapse to ~49,998 and discovered_link_count under-reports.
    """
    counts = _count_parse_html_tree(monkeypatch)

    source = canonical("http://example.com/")
    many = "<html><body>" + "".join(f'<a href="/p{i}">link{i}</a>' for i in range(55_000)) + "</body></html>"
    result = extract_post_fetch_discovery(
        many,
        source,
        include_links=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert counts["parse_html_tree"] == 1
    assert result["discovered_link_count"] == 55_000
    assert len(result["discovered_links"]) == 250  # max_links caps the returned list


def test_discovery_over_max_dom_depth_uncapped_fallback(monkeypatch):
    """DOM depth 60 exceeds max_dom_depth=50: uncapped fallback finds the deep
    link and deep rel=next page. Kills the truncation-fallback-removed mutant."""
    counts = _count_parse_html_tree(monkeypatch)

    source = canonical("http://example.com/")
    deep = "<div>" * 60 + '<a href="/deep">deep</a><a href="/next" rel="next">next</a>' + "</div>" * 60
    result = extract_post_fetch_discovery(
        deep,
        source,
        include_links=True,
        include_js_endpoints=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert counts["parse_html_tree"] == 1
    assert result["discovered_link_count"] == 2
    assert result["next_page_url"] == canonical("http://example.com/next")


def test_discovery_at_dom_node_cap_not_truncated(monkeypatch):
    """Exactly 50,000 DOM nodes is at the cap: not truncated, all links found.

    Kills the mutant: an off-by-one cap that truncates at exactly max_dom_nodes.
    """
    counts = _count_parse_html_tree(monkeypatch)

    source = canonical("http://example.com/")
    links = "".join(f'<a href="/p{i}">link{i}</a>' for i in range(49_998))
    at_cap = "<html><body>" + links + "</body></html>"
    result = extract_post_fetch_discovery(
        at_cap,
        source,
        include_links=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert counts["parse_html_tree"] == 1
    assert result["discovered_link_count"] == 49_998
    assert len(result["discovered_links"]) == 250


def test_discovery_just_under_dom_node_cap_not_truncated(monkeypatch):
    """49,999 DOM nodes is under the cap: not truncated, all links found.

    Kills the mutant: a cap that under-counts and truncates just under the limit.
    """
    counts = _count_parse_html_tree(monkeypatch)

    source = canonical("http://example.com/")
    links = "".join(f'<a href="/p{i}">link{i}</a>' for i in range(49_997))
    under_cap = "<html><body>" + links + "</body></html>"
    result = extract_post_fetch_discovery(
        under_cap,
        source,
        include_links=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert counts["parse_html_tree"] == 1
    assert result["discovered_link_count"] == 49_997
    assert len(result["discovered_links"]) == 250


def test_discovery_at_dom_depth_cap_not_truncated(monkeypatch):
    """A link at depth 50 (max_dom_depth) is at the cap: not truncated, found.

    Kills the mutant: a depth cap that refuses at exactly max_dom_depth.
    """
    counts = _count_parse_html_tree(monkeypatch)

    source = canonical("http://example.com/")
    at_cap = "<div>" * 49 + '<a href="/atcap">at cap</a>' + "</div>" * 49
    result = extract_post_fetch_discovery(
        at_cap,
        source,
        include_links=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert counts["parse_html_tree"] == 1
    assert result["discovered_link_count"] == 1
    assert {str(link.normalized_url) for link in result["discovered_links"]} == {
        "http://example.com/atcap",
    }


def test_discovery_malformed_unclosed_a_uncapped_fallback(monkeypatch):
    """Unclosed <a> tags: base behaviour finds both links via uncapped parsing.

    Kills the mutant: remove the truncation fallback -> the bounded DOM drops
    the malformed links (0 vs 2).
    """
    counts = _count_parse_html_tree(monkeypatch)

    source = canonical("http://example.com/")
    malformed = '<a href="/a">one</a> <a href="/b">two'
    result = extract_post_fetch_discovery(
        malformed,
        source,
        include_links=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert counts["parse_html_tree"] == 1
    assert result["discovered_link_count"] == 2
    assert {link.url for link in result["discovered_links"]} == {"/a", "/b"}


def test_discovery_unicode_links_uncapped_fallback(monkeypatch):
    """Unicode hrefs and text survive uncapped fallback parsing.

    Kills the mutant: remove the truncation fallback -> unicode links dropped
    on the truncated path.
    """
    counts = _count_parse_html_tree(monkeypatch)

    source = canonical("http://example.com/")
    unicode_html = '<html><body><a href="/página">página</a><a href="/日本語">日本語</a></body></html>'
    result = extract_post_fetch_discovery(
        unicode_html,
        source,
        include_links=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert counts["parse_html_tree"] == 1
    assert result["discovered_link_count"] == 2
    assert {str(link.normalized_url) for link in result["discovered_links"]} == {
        "http://example.com/página",
        "http://example.com/日本語",
    }
