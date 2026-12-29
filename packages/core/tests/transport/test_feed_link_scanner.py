"""Feed link scanning: linear, no bounded-regex scan (issue #2408)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import crawlutron.transport.fetch_policy as fp
import safe_url.safe_regex as sr
from safe_url.normalized_url import NormalizedUrl
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, admitted

if TYPE_CHECKING:
    import pytest


def _base() -> NormalizedUrl:
    return admitted("https://example.test/blog/page.html", policy=UNRESTRICTED_HOST_POLICY)


def test_collect_feeds_does_not_use_bounded_regex(monkeypatch: pytest.MonkeyPatch) -> None:
    """The feed scan is linear; reintroducing bounded regex must be visible."""
    import crawlutron.safety.safe_regex as core_sr

    calls: list[tuple[str, object]] = []
    real_match = sr.match_bounded
    real_compile = sr.compile_bounded

    def tracked_match(*args, **kwargs):
        calls.append(("match", args[:1]))
        return real_match(*args, **kwargs)

    def tracked_compile(*args, **kwargs):
        calls.append(("compile", args[:1]))
        return real_compile(*args, **kwargs)

    monkeypatch.setattr(sr, "match_bounded", tracked_match)
    monkeypatch.setattr(sr, "compile_bounded", tracked_compile)
    monkeypatch.setattr(core_sr, "match_bounded", tracked_match)
    monkeypatch.setattr(core_sr, "compile_bounded", tracked_compile)
    if hasattr(fp, "match_bounded"):
        monkeypatch.setattr(fp, "match_bounded", tracked_match)
    if hasattr(fp, "compile_bounded"):
        monkeypatch.setattr(fp, "compile_bounded", tracked_compile)

    html = '<link rel="alternate" type="application/rss+xml" href="/feed.xml">'
    result = fp._collect_feeds(html, _base())
    assert result == ["https://example.test/feed.xml"]
    assert calls == []


def test_collect_feeds_rss_and_atom() -> None:
    html = """
    <html><head>
    <link rel="alternate" type="application/rss+xml" href="/rss.xml">
    <link rel="alternate" type="application/atom+xml" href="/atom.xml">
    </head></html>
    """
    assert fp._collect_feeds(html, _base()) == [
        "https://example.test/rss.xml",
        "https://example.test/atom.xml",
    ]


def test_collect_feeds_case_insensitive_and_quotes() -> None:
    html = (
        '<LINK REL="ALTERNATE" TYPE="APPLICATION/RSS+XML" HREF="/UPPER.XML">'
        "<link rel='alternate' type='application/atom+xml' href='/single.xml'>"
    )
    assert fp._collect_feeds(html, _base()) == [
        "https://example.test/UPPER.XML",
        "https://example.test/single.xml",
    ]


def test_collect_feeds_ignores_non_feed_alternate() -> None:
    html = """
    <link rel="alternate stylesheet" type="text/css" href="/style.css">
    <link rel="alternate" type="application/rss+xml" href="/feed.xml">
    <link rel="canonical" href="/canon">
    """
    assert fp._collect_feeds(html, _base()) == ["https://example.test/feed.xml"]


def test_collect_feeds_resolves_relative_href() -> None:
    html = '<link rel="alternate" type="application/rss+xml" href="../feed.xml">'
    base = admitted("https://example.test/blog/page.html", policy=UNRESTRICTED_HOST_POLICY)
    assert fp._collect_feeds(html, base) == ["https://example.test/feed.xml"]


def test_collect_feeds_skips_malformed_or_missing_href() -> None:
    html = """
    <link rel="alternate" type="application/rss+xml">
    <link rel="alternate" type="application/rss+xml" href="">
    <link rel="alternate" type="application/rss+xml" href="/ok.xml">
    """
    assert fp._collect_feeds(html, _base()) == ["https://example.test/ok.xml"]


def test_collect_feeds_none_and_large_input() -> None:
    assert fp._collect_feeds(None, _base()) == []
    # Large input with no link tags: linear scan must complete (no regex timeout).
    big = "x" * 200_000 + '<link rel="alternate" type="application/rss+xml" href="/late.xml">'
    assert fp._collect_feeds(big, _base()) == ["https://example.test/late.xml"]


def test_collect_feeds_href_before_rel() -> None:
    html = '<link href="/first.xml" type="application/atom+xml" rel="alternate">'
    assert fp._collect_feeds(html, _base()) == ["https://example.test/first.xml"]
