"""Sitemap locs: urlset page locs and sitemapindex child sitemaps as their own list."""

from __future__ import annotations

from html import unescape

from crawlutron_extract._html_common import resolve_or_admit
from crawlutron_extract.limits import ExtractLimits
from safe_url import HostPolicy, NormalizedUrl
from safe_url.sitemap_tags import (
    collapse_whitespace,
    contains_dtd_or_entity_declaration,
    iter_loc_bodies_with_attributes,
    iter_sitemap_close_starts,
    iter_sitemap_open_starts,
)

__all__ = ["extract_sitemap_locs"]


def _collect_sitemap_events(text: str) -> tuple[list[tuple[int, str]], list[str]]:
    """Walk sitemap open/close tags and <loc> matches in document order."""
    events: list[tuple[int, str]] = []
    loc_bodies: list[str] = []
    for start in iter_sitemap_open_starts(text):
        events.append((start, "open"))
    for start in iter_sitemap_close_starts(text):
        events.append((start, "close"))
    for start, body in iter_loc_bodies_with_attributes(text):
        events.append((start, "loc"))
        loc_bodies.append(body)
    events.sort(key=lambda event: event[0])
    return events, loc_bodies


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
    if contains_dtd_or_entity_declaration(text):
        return [], []
    page_locs: list[NormalizedUrl] = []
    sitemap_locs: list[NormalizedUrl] = []
    seen: set[str] = set()
    max_links = limits.max_links
    events, loc_bodies = _collect_sitemap_events(text)
    depth = 0
    loc_idx = 0
    for _pos, kind in events:
        if kind == "open":
            depth += 1
        elif kind == "close":
            depth -= 1
        else:
            body = loc_bodies[loc_idx]
            loc_idx += 1
            raw = collapse_whitespace(unescape(body)).strip()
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
