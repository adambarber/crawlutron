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
from crawlutron_extract.url_carrier import caller_visible_normalized, caller_visible_url
from safe_url import HostPolicy, NormalizedUrl

__all__ = ["LinkRecord", "extract_discovered_links"]

_DROP_SCHEMES = ("#", "mailto:", "tel:", "javascript:", "data:")


def _init_link_state(base: NormalizedUrl | None, limits: ExtractLimits):
    source_host = base.host if base is not None else ""
    return source_host, [], set(), 0, limits.max_links, base


def _adopt_base(
    href: str,
    current_base: NormalizedUrl | None,
    base: NormalizedUrl | None,
) -> NormalizedUrl | None:
    admitted = resolve_or_admit(href, current_base or base, HostPolicy.unrestricted())
    return admitted if admitted is not None else current_base


@dataclass(frozen=True)
class LinkRecord:
    """One admitted discovered link and what the caller may queue from it."""

    normalized_url: NormalizedUrl
    raw_href: str
    text: str
    rel: tuple[str, ...]
    is_same_host: bool
    #: True when the anchor carried no text child of its own: the display text
    #: came from the shared attribute fallback, or is absent.
    no_text: bool = False


def _anchor_display_text(text_body: str, fallback: str) -> tuple[str, bool]:
    """Display text and whether the anchor had a text child of its own.

    Admitted on ``href`` alone; without a text child the display text is the
    attribute fallback and ``no_text`` is True.
    """
    text = text_body or fallback
    return text, not bool(text_body)


def _admit_link(
    href: str,
    text: str,
    no_text: bool,
    rel: tuple[str, ...],
    seen: set[str],
    links: list[LinkRecord],
    max_links: int,
    base: NormalizedUrl | None,
    source_host: str,
    current_base: NormalizedUrl | None,
) -> tuple[NormalizedUrl | None, int]:
    """Admit one link: drop schemes, resolve, dedupe, cap, translate to a record.

    Returns (new_base, refused_delta).
    """
    refused_delta = 0
    admitted: NormalizedUrl | None = None
    if href and not href.startswith(_DROP_SCHEMES):
        admitted = resolve_or_admit(href, current_base or base, HostPolicy.unrestricted())
    if admitted is None:
        refused_delta = 1
    else:
        visible = caller_visible_normalized(admitted, policy=admitted.policy)
        if visible.raw not in seen:
            seen.add(visible.raw)
            if len(links) < max_links:
                links.append(
                    LinkRecord(
                        normalized_url=visible,
                        raw_href=caller_visible_url(href) if href else href,
                        text=text,
                        rel=rel,
                        is_same_host=visible.host == source_host,
                        no_text=no_text,
                    )
                )
    return current_base, refused_delta


def _tree_fallback(node) -> str:
    """The anchor's display fallback over its subtree, in document order.

    The same two rules as the tokenizer path, through the same helpers: the
    anchor's own aria-label/title, then the first image's alt/title.
    """
    fallback = AnchorScanner.own_fallback(node.attrs)
    stack = list(reversed(node.children))
    while stack and not fallback:
        child = stack.pop()
        fallback = AnchorScanner.image_fallback(child.tag, child.attrs, fallback)
        stack.extend(reversed(child.children))
    return fallback


def _scan_tree(tree, text, base, limits):
    """Walk a pre-built DOM for admitted links; returns (links, refused)."""
    source_host, links, seen, refused, max_links, current_base = _init_link_state(base, limits)

    def visit(node, current_base):
        nonlocal refused
        if node.tag == "base":
            href = (node.get_attribute("href") or "").strip()
            if href:
                current_base = _adopt_base(href, current_base, base)
            return current_base
        if node.tag == "a":
            href = (node.get_attribute("href") or "").strip()
            rel = tuple((node.get_attribute("rel") or "").split())
            text_body = " ".join(node.get_text().split())
            text, no_text = _anchor_display_text(text_body, _tree_fallback(node))
            current_base, admitted_delta = _admit_link(
                href, text, no_text, rel, seen, links, max_links, base, source_host, current_base
            )
            refused += admitted_delta
            return current_base
        for child in node.children:
            current_base = visit(child, current_base)
        return current_base

    visit(tree, current_base)
    return links, refused


def _scan_html(text, base, limits):
    """Parse HTML text for admitted links; returns (links, refused)."""
    source_host, links, seen, refused, max_links, current_base = _init_link_state(base, limits)

    def admit(href: str, text: str, no_text: bool, rel: tuple[str, ...]) -> None:
        nonlocal refused, current_base
        current_base, delta = _admit_link(
            href, text, no_text, rel, seen, links, max_links, base, source_host, current_base
        )
        refused += delta

    class _Scanner(AnchorScanner):
        def on_anchor(self, href, text, rel):
            display_text, no_text = _anchor_display_text(text, self._link_fallback)
            admit(href, display_text, no_text, rel)

    class _P(HtmlParser):
        def handle_starttag(self, tag, attrs):
            nonlocal current_base
            attr_dict = tag_attrs(attrs)
            if tag == "base":
                href = attr_dict.get("href", "").strip()
                if href:
                    current_base = _adopt_base(href, current_base, base)
                return
            scanner.handle_starttag(tag, attr_dict)

        def handle_endtag(self, tag):
            scanner.handle_endtag(tag)

        def handle_data(self, data):
            scanner.handle_data(data)

    scanner = _Scanner()
    parser = _P()
    parser.feed(text)
    parser.close()
    return links, refused


def extract_discovered_links(
    html: bytes | str,
    source_url: str | NormalizedUrl | None,
    *,
    limits: ExtractLimits | None = None,
    tree: object = None,
) -> tuple[list[LinkRecord], int]:
    """Admitted links and the refusal count, capped after admission.

    When tree is supplied (a DOM already built by a single parse) the links
    are walked from it instead of parsing html a second time.
    """
    text, base, limits = prepare(html, source_url, limits)
    if tree is not None:
        return _scan_tree(tree, text, base, limits)
    return _scan_html(text, base, limits)
