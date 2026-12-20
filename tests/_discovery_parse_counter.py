"""Counts post-fetch discovery HTML parses through the monkeypatched seam."""

from __future__ import annotations

from crawlutron.extraction.discovery import extract_post_fetch_discovery
from tests._policy_factories import UNRESTRICTED_HOST_POLICY


def count_parse_html_tree(monkeypatch):
    import crawlutron.extraction.discovery as disc

    counts = {"parse_html_tree": 0}
    real_pht = disc.parse_html_tree

    def counting_pht(html, *a, **k):
        counts["parse_html_tree"] += 1
        return real_pht(html, *a, **k)

    monkeypatch.setattr(disc, "parse_html_tree", counting_pht)
    return counts


def discover_with_parse_count(monkeypatch, source, html, **options):
    """Run link discovery over ``html`` and assert it parsed the HTML exactly once."""
    counts = count_parse_html_tree(monkeypatch)
    result = extract_post_fetch_discovery(
        html, source, include_links=True, host_policy=UNRESTRICTED_HOST_POLICY, **options
    )
    assert counts["parse_html_tree"] == 1
    return result


__all__ = ["count_parse_html_tree", "discover_with_parse_count"]
