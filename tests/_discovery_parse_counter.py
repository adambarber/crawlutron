"""Counts post-fetch discovery HTML parses through the monkeypatched seam."""

from __future__ import annotations


def count_parse_html_tree(monkeypatch):
    import crawlutron.extraction.discovery as disc

    counts = {"parse_html_tree": 0}
    real_pht = disc.parse_html_tree

    def counting_pht(html, *a, **k):
        counts["parse_html_tree"] += 1
        return real_pht(html, *a, **k)

    monkeypatch.setattr(disc, "parse_html_tree", counting_pht)
    return counts
