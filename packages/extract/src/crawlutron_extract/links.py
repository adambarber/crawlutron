"""Discovered links: base href, safe_url admission, dedup, cap, refusals."""

from __future__ import annotations

from dataclasses import dataclass

from crawlutron_extract._html_common import (
    AnchorScanner,
    HtmlParser,
    prepare,
    resolve_or_admit,
    tag_attrs,
)
from crawlutron_extract.limits import ExtractLimits
from safe_url import HostPolicy, NormalizedUrl

__all__ = ["LinkRecord", "extract_discovered_links"]

_DROP_SCHEMES = ("#", "mailto:", "tel:", "javascript:", "data:")


@dataclass(frozen=True)
class LinkRecord:
    """One admitted discovered link and what the caller may queue from it."""

    normalized_url: NormalizedUrl
    raw_href: str
    text: str
    rel: tuple[str, ...]
    is_same_host: bool


def _admit_link(
    href,
    text_body,
    rel,
    current_base,
    base,
    source_host,
    seen,
    links,
    refused,
    max_links,
    policy,
):
    """Admit one link: drop schemes, resolve, dedupe, cap, translate to a record.

    Returns (current_base, refused).
    """
    if not href and not text_body:
        return current_base, refused
    if href.startswith(_DROP_SCHEMES):
        return current_base, refused + 1
    admitted = resolve_or_admit(href, current_base or base, policy)
    if admitted is None:
        return current_base, refused + 1
    if admitted.raw in seen:
        return current_base, refused
    seen.add(admitted.raw)
    if len(links) >= max_links:
        return current_base, refused
    links.append(
        LinkRecord(
            normalized_url=admitted,
            raw_href=href,
            text=text_body,
            rel=rel,
            is_same_host=admitted.host == source_host,
        )
    )
    return current_base, refused


def _adopt_base(href, current_base, base, policy):
    """Resolve a ``<base href>`` against ``current_base or base``."""
    target = current_base or base
    admitted = resolve_or_admit(href, target, policy)
    return admitted if admitted is not None else current_base


def _extract_links_tree(tree, base, current_base, source_host, limits, seen, links, refused, policy):
    """Visit DOM tree nodes to find and admit links."""

    def visit(node, current_base, refused):
        if node.tag == "base":
            href = (node.get_attribute("href") or "").strip()
            if href:
                current_base = _adopt_base(href, current_base, base, policy)
            return current_base, refused
        if node.tag == "a":
            href = (node.get_attribute("href") or "").strip()
            rel = tuple((node.get_attribute("rel") or "").split())
            text_body = " ".join(node.get_text().split())
            current_base, refused = _admit_link(
                href,
                text_body,
                rel,
                current_base,
                base,
                source_host,
                seen,
                links,
                refused,
                limits.max_links,
                policy,
            )
            return current_base, refused
        for child in node.children:
            current_base, refused = visit(child, current_base, refused)
        return current_base, refused

    current_base, refused = visit(tree, current_base, refused)
    return current_base, refused


def extract_discovered_links(
    html: bytes | str,
    source_url: str | NormalizedUrl | None,
    *,
    limits: ExtractLimits | None = None,
    tree: object = None,
) -> tuple[list[LinkRecord], int]:
    """Admitted links and the refusal count, capped after admission.

    When ``tree`` is supplied (a DOM already built by a single parse) the links
    are walked from it instead of parsing ``html`` a second time.
    """
    policy = HostPolicy.unrestricted()
    text, base, limits = prepare(html, source_url, limits)
    source_host = base.host if base is not None else ""
    links: list[LinkRecord] = []
    seen: set[str] = set()
    refused = 0
    max_links = limits.max_links
    current_base = base

    if tree is not None:
        current_base, refused = _extract_links_tree(
            tree, base, current_base, source_host, limits, seen, links, refused, policy
        )
        return links, refused

    class _Scanner(AnchorScanner):
        def on_anchor(self, href: str, text: str, rel: tuple[str, ...]) -> None:
            nonlocal current_base, refused
            current_base, refused = _admit_link(
                href, text, rel, current_base, base, source_host, seen, links, refused, max_links, policy
            )

    class _P(HtmlParser):
        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            nonlocal current_base
            attr_dict = tag_attrs(attrs)
            if tag == "base":
                href = attr_dict.get("href", "").strip()
                if href:
                    current_base = _adopt_base(href, current_base, base, policy)
                return
            scanner.handle_starttag(tag, attr_dict)

        def handle_endtag(self, tag: str) -> None:
            scanner.handle_endtag(tag)

        def handle_data(self, data: str) -> None:
            scanner.handle_data(data)

    scanner = _Scanner()
    parser = _P()
    parser.feed(text)
    parser.close()
    return links, refused
