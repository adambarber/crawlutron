"""Pagination detection: rel=next on <a> and <link>, resolved, non-http dropped."""

from __future__ import annotations

from html import parser as html_parser

from crawlutron_extract._html_common import tag_attrs
from crawlutron_extract.url_carrier import project_reference
from safe_url import HostPolicy, NormalizedUrl, admit_or_none

__all__ = ["detect_pagination"]


def detect_pagination(
    html: bytes | str,
    final_url: str | NormalizedUrl | None,
    *,
    tree: object = None,
) -> NormalizedUrl | None:
    """First rel=next href resolved against final_url; None when absent or non-http.

    When ``tree`` is supplied (a DOM already built by a single parse) the
    ``rel=next`` scan walks it instead of parsing ``html`` a second time.
    """
    if not html or final_url is None:
        return None
    base = (
        final_url
        if isinstance(final_url, NormalizedUrl)
        else admit_or_none(final_url, policy=HostPolicy.unrestricted())
    )
    if base is None:
        return None
    found: list[NormalizedUrl] = []

    if tree is not None:

        def visit(node) -> None:
            if node.tag in ("a", "link"):
                rel = (node.get_attribute("rel") or "").lower()
                href = (node.get_attribute("href") or "").strip()
                if "next" in rel.split() and href:
                    outcome = project_reference(href, base=base, policy=base.policy, keep_fragment=True)
                    if outcome.refusal is None and outcome.resolved is not None:
                        found.append(outcome.resolved)
            for child in node.children:
                visit(child)

        visit(tree)
        return found[0] if found else None

    text = html.decode("utf-8", "replace") if isinstance(html, bytes) else html
    return _pagination_from_html(text, base, found)


def _pagination_from_html(text: str, base: NormalizedUrl, found: list[NormalizedUrl]) -> NormalizedUrl | None:
    """Parse HTML text for a rel=next link resolved against ``base``."""

    class _P(html_parser.HTMLParser):
        def __init__(self, base_url: NormalizedUrl) -> None:
            super().__init__(convert_charrefs=True)
            self.base_url = base_url

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag not in ("a", "link"):
                return
            attr_dict = tag_attrs(attrs)
            rel = attr_dict.get("rel", "").lower()
            href = attr_dict.get("href", "").strip()
            if "next" not in rel.split():
                return
            if not href:
                return
            admitted = project_reference(
                href, base=self.base_url, policy=self.base_url.policy, keep_fragment=True
            ).resolved
            if admitted is not None:
                found.append(admitted)

    parser = _P(base)
    parser.feed(text)
    parser.close()
    return found[0] if found else None
