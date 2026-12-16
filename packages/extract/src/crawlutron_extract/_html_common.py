"""Shared HTML parse helpers over html.parser attr lists."""

from __future__ import annotations

from html import parser as html_parser
from urllib.parse import urljoin

from crawlutron_extract.limits import ExtractLimits
from safe_url import HostPolicy, NormalizedUrl, admit_or_none

__all__ = ["AnchorScanner", "HtmlParser", "prepare", "resolve_or_admit", "tag_attrs"]


class HtmlParser(html_parser.HTMLParser):
    """Base parser for single-pass HTML discovery: charrefs converted."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)


def resolve_or_admit(
    href: str,
    target: NormalizedUrl | str | None,
    policy: HostPolicy,
    *,
    refuse_without_target: bool = False,
) -> NormalizedUrl | None:
    """Resolve href against target, or admit it outright when there is no base URL.

    A NormalizedUrl base resolves under its own admission; a str base is joined
    RFC 3986 first. refuse_without_target turns a missing base into a refusal.
    """
    if target is None:
        return None if refuse_without_target else admit_or_none(href, policy=policy)
    if isinstance(target, NormalizedUrl):
        return target.resolve(href)
    return admit_or_none(urljoin(target, href), policy=policy)


def prepare(
    html: bytes | str,
    source_url: str | NormalizedUrl | None,
    limits: ExtractLimits | None = None,
) -> tuple[str, NormalizedUrl | None, ExtractLimits]:
    """Decode html, admit the source URL, and apply the default limits."""
    if limits is None:
        limits = ExtractLimits()
    text = html.decode("utf-8", "replace") if isinstance(html, bytes) else html
    base: NormalizedUrl | None = None
    if isinstance(source_url, NormalizedUrl):
        base = source_url
    elif source_url is not None:
        admitted = admit_or_none(source_url, policy=HostPolicy.unrestricted())
        if admitted is not None:
            base = admitted
    return text, base, limits


def tag_attrs(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
    """html.parser's (name, value) pairs as a string dict, values normalised."""
    return {name: (value or "") for name, value in attrs}


class AnchorScanner:
    """The ``<a>`` text/rel state machine every link collector drives.

    One home for start/data/end tracking: a collector subclasses this and turns the
    closed anchor into whatever record it owns, instead of re-writing the nonlocals.
    """

    def __init__(self) -> None:
        super().__init__()
        self._in_link = False
        self._link_url = ""
        self._link_rel: tuple[str, ...] = ()
        self._link_text_parts: list[str] = []
        #: Display text carried by attributes when the anchor has no text child:
        #: the anchor's own aria-label/title, else the first inner image's alt/title.
        self._link_fallback = ""

    @staticmethod
    def own_fallback(attrs: dict[str, str]) -> str:
        """The anchor's own attribute fallback: its aria-label, else its title."""
        return attrs.get("aria-label") or attrs.get("title") or ""

    @staticmethod
    def image_fallback(tag: str, attrs: dict[str, str], current: str) -> str:
        """One inner start tag's contribution: the first image's alt, else title.

        The one rule both link collectors apply event by event, so the tokenizer
        and the tree walk cannot disagree about which image's text wins.
        """
        if tag != "img" or current:
            return current
        return attrs.get("alt") or attrs.get("title") or ""

    @property
    def in_link(self) -> bool:
        """Whether the parser is inside an ``<a>``."""
        return self._in_link

    def scan_starttag(self, tag: str, attrs: dict[str, str]) -> None:
        """Open an anchor on ``<a>``; remember the first usable attribute fallback."""
        if tag == "a":
            self._in_link = True
            self._link_url = attrs.get("href", "").strip()
            self._link_rel = tuple(attrs.get("rel", "").split())
            self._link_text_parts = []
            self._link_fallback = self.own_fallback(attrs)
            return
        if self._in_link:
            self._link_fallback = self.image_fallback(tag, attrs, self._link_fallback)

    def scan_data(self, data: str) -> None:
        """Collect anchor text while inside one."""
        if self._in_link:
            self._link_text_parts.append(data)

    def scan_endtag(self, tag: str) -> tuple[str, str, tuple[str, ...]] | None:
        """Close the anchor on ``</a>``: ``(href, collapsed text, rel)``, else None."""
        if tag != "a" or not self._in_link:
            return None
        self._in_link = False
        href = self._link_url
        rel = self._link_rel
        text = " ".join("".join(self._link_text_parts).split())
        self._link_url = ""
        self._link_rel = ()
        self._link_text_parts = []
        return href, text, rel

    def handle_starttag(self, tag: str, attrs: dict[str, str]) -> None:
        """``html.parser``-shaped door: the parser hands the scanner its start tags."""
        self.scan_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        """``html.parser``-shaped door: anchor text accumulates inside a link."""
        self.scan_data(data)

    def handle_endtag(self, tag: str) -> None:
        """``html.parser``-shaped door: a closed anchor reaches :meth:`on_anchor`."""
        closed = self.scan_endtag(tag)
        if closed is not None:
            self.on_anchor(*closed)

    def on_anchor(self, href: str, text: str, rel: tuple[str, ...]) -> None:
        """What one closed anchor becomes: the one thing a collector must decide."""
        raise NotImplementedError
