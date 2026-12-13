"""Sitemap locs: urlset page locs and sitemapindex child sitemaps as their own list."""

from __future__ import annotations

from html import unescape

from crawlutron_extract._html_common import resolve_or_admit
from crawlutron_extract.limits import ExtractLimits
from crawlutron_extract.text_format import DOCTYPE_RE
from safe_url import HostPolicy, NormalizedUrl
from safe_url.safe_regex import DEFAULT_MATCH_TIMEOUT_SECONDS, compile_bounded, match_bounded

__all__ = ["extract_sitemap_locs"]

#: Entity declarations share the DTD refusal of the existing XML path.
_ENTITY_RE = compile_bounded(r"(?i)<!ENTITY\s")
#: A tag body stops at ``<``: an unbounded ``[^>]*`` re-scans every byte after each
#: candidate start, so a body with no ``>`` costs O(n^2) on untrusted input.
_LOC_RE = compile_bounded(r"(?is)<loc\b[^<>]*>([^<]*)</loc>")
_SITEMAP_OPEN_RE = compile_bounded(r"(?i)<sitemap\b[^<>]*>")
_SITEMAP_CLOSE_RE = compile_bounded(r"(?i)</sitemap\s*>")
_WHITESPACE_RE = compile_bounded(r"\s+")


def _collect_sitemap_events(text: str) -> tuple[list[tuple[int, str]], list]:
    """Walk sitemap open/close tags and <loc> matches in document order."""
    events: list[tuple[int, str]] = []
    loc_matches: list = []
    for m in match_bounded(_SITEMAP_OPEN_RE, text, op="finditer"):
        events.append((m.start(), "open"))
    for m in match_bounded(_SITEMAP_CLOSE_RE, text, op="finditer"):
        events.append((m.start(), "close"))
    for m in match_bounded(_LOC_RE, text, op="finditer"):
        events.append((m.start(), "loc"))
        loc_matches.append(m)
    events.sort(key=lambda e: e[0])
    return events, loc_matches


def extract_sitemap_locs(
    xml: bytes | str,
    *,
    limits: ExtractLimits | None = None,
) -> tuple[list[NormalizedUrl], list[NormalizedUrl]]:
    """Page locs and child sitemap URLs, each in first-seen order, deduped and capped.

    A DTD or entity declaration refuses the whole document, matching the
    existing XML path. Relative locs are refused without a source URL.
    """
    if limits is None:
        limits = ExtractLimits()
    if isinstance(xml, bytes):
        if len(xml) > limits.max_input_bytes:
            return [], []
        text = xml.decode("utf-8", "replace")
    else:
        if len(xml.encode("utf-8")) > limits.max_input_bytes:
            return [], []
        text = xml
    if DOCTYPE_RE.search(text) or _ENTITY_RE.search(text):
        return [], []
    page_locs: list[NormalizedUrl] = []
    sitemap_locs: list[NormalizedUrl] = []
    seen: set[str] = set()
    max_links = limits.max_links
    events, loc_matches = _collect_sitemap_events(text)
    depth = 0
    loc_idx = 0
    for _pos, kind in events:
        if kind == "open":
            depth += 1
        elif kind == "close":
            depth -= 1
        else:
            m = loc_matches[loc_idx]
            loc_idx += 1
            raw = _WHITESPACE_RE.sub(" ", unescape(m.group(1)), timeout=DEFAULT_MATCH_TIMEOUT_SECONDS).strip()
            if not raw:
                continue
            admitted = resolve_or_admit(raw, None, HostPolicy.unrestricted())
            if admitted is None:
                continue
            if admitted.raw in seen:
                continue
            seen.add(admitted.raw)
            if len(page_locs) + len(sitemap_locs) >= max_links:
                return page_locs, sitemap_locs
            (sitemap_locs if depth > 0 else page_locs).append(admitted)
    return page_locs, sitemap_locs
