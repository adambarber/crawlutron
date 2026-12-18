"""Metadata collector observed during the same streaming pass as the extractor.

Delegated handler calls from ``_HTMLExtractor``; one parse, no DOM.
Mirrors core's ``PageMetadata`` key set (see ``crawlutron.models.page_metadata``).
"""

from __future__ import annotations

from crawlutron_extract._html_common import resolve_or_admit
from crawlutron_extract.json_door import parse_json
from crawlutron_extract.limits import CappedText, ExtractLimits, cap_attr
from safe_url import HostPolicy, NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_url

__all__ = ["MetadataCollector"]

_OG_NAMES = {
    "og:title": "og_title",
    "og:description": "og_description",
    "og:image": "og_image",
    "og:url": "og_url",
    "og:type": "og_type",
    "og:site_name": "og_site_name",
}

_TWITTER_NAMES = {
    "twitter:card": "twitter_card",
    "twitter:title": "twitter_title",
    "twitter:description": "twitter_description",
    "twitter:image": "twitter_image",
}

_REL_FAVICON = frozenset({"icon", "shortcut icon", "apple-touch-icon"})

#: Metadata keys that hold a URL, derived from the two meta-name maps above.
_URL_METADATA_KEYS = frozenset(
    {"canonical_url", "favicon"}
    | {
        mapped
        for mapped in (*_OG_NAMES.values(), *_TWITTER_NAMES.values())
        if mapped.endswith(("_url", "_image"))
    }
)


class MetadataCollector:
    """Collects ``<meta>``/``<link>``/``<script>`` metadata during one pass.

    ``base_url`` is the document's resolution base, refreshed on ``<base href>``.
    """

    def __init__(self, base_url: NormalizedUrl | None = None, limits: ExtractLimits | None = None) -> None:
        self.base_url = base_url
        self._limits = ExtractLimits() if limits is None else limits
        self._values: dict[str, str] = {}
        self._html_lang: str | None = None
        self._meta_lang: str | None = None
        self._json_ld: list[str] = []
        self._json_ld_total = 0
        self._in_json_ld = False
        self._json_ld_parts: list[str] = []
        self._json_ld_len = 0
        self._json_ld_block_capped = False
        self._metadata_capped = False
        self._hreflang: str | None = None
        self._canonical: str | None = None
        self._favicon: str | None = None
        self._title = CappedText(self._limits.max_text_chars)
        self._in_title = False

    @property
    def title_capped(self) -> bool:
        return self._title.capped

    @property
    def metadata_capped(self) -> bool:
        return self._metadata_capped

    def _bounded_attr(self, value: str) -> str:
        """Cap one metadata attribute value at max_attr_chars, recording the cap."""
        if len(value) > self._limits.max_attr_chars:
            self._metadata_capped = True
            return cap_attr(value, self._limits)
        return value

    def set_base_url(self, base_url: NormalizedUrl | None) -> None:
        self.base_url = base_url

    def handle_starttag(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "html":
            lang = self._bounded_attr((attrs.get("lang") or "").strip())
            if lang:
                self._html_lang = lang
        elif tag == "title":
            self._in_title = True
        elif tag == "link":
            self._handle_link(attrs)
        elif tag == "meta":
            self._handle_meta(attrs)
        elif tag == "script":
            if (attrs.get("type") or "").lower() == "application/ld+json":
                self._in_json_ld = True
                self._json_ld_parts = []
                self._json_ld_len = 0
                self._json_ld_block_capped = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title.append(data)
        elif self._in_json_ld:
            remaining = self._limits.max_text_chars - self._json_ld_len
            if len(data) > remaining:
                if remaining > 0:
                    self._json_ld_parts.append(data[:remaining])
                    self._json_ld_len += remaining
                self._json_ld_block_capped = True
                self._metadata_capped = True
            elif data:
                self._json_ld_parts.append(data)
                self._json_ld_len += len(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._in_json_ld:
            self._in_json_ld = False
            block = "".join(self._json_ld_parts).strip()
            capped = self._json_ld_block_capped
            self._json_ld_parts = []
            self._json_ld_len = 0
            self._json_ld_block_capped = False
            if capped:
                self._metadata_capped = True
                return
            if not block:
                return
            try:
                parse_json(block, expected=(dict, list))  # validate only; enforce JSON-LD root shape
            except ValueError:
                pass
            else:
                self._store_json_ld(block)

    def _store_json_ld(self, block: str) -> None:
        """Append one complete validated JSON-LD block within the shared character budget."""
        separator = 1 if self._json_ld else 0
        allowed = self._limits.max_text_chars - self._json_ld_total - separator
        if allowed <= 0 or len(block) > allowed:
            self._metadata_capped = True
            return
        self._json_ld.append(block)
        self._json_ld_total += separator + len(block)

    def _resolve(self, href: str, policy: HostPolicy) -> str | None:
        if not href:
            return None
        resolved = resolve_or_admit(href, self.base_url, policy, refuse_without_target=True)
        return resolved._raw if resolved is not None else None

    def _handle_link(self, attrs: dict[str, str]) -> None:
        raw_href = attrs.get("href") or ""
        if not raw_href:
            return
        rel = (attrs.get("rel") or "").lower()
        raw_hreflang = (attrs.get("hreflang") or "").strip()
        needs_canonical = "canonical" in rel and self._canonical is None
        needs_favicon = any(token in rel for token in _REL_FAVICON) and self._favicon is None
        needs_hreflang = bool(raw_hreflang) and self._hreflang is None
        if not (needs_canonical or needs_favicon or needs_hreflang):
            return
        if needs_canonical or needs_favicon:
            href = self._bounded_attr(raw_href)
            if href:
                if needs_canonical:
                    self._canonical = href
                if needs_favicon:
                    self._favicon = href
        if needs_hreflang:
            hreflang = self._bounded_attr(raw_hreflang)
            if hreflang:
                self._hreflang = hreflang

    def _handle_meta(self, attrs: dict[str, str]) -> None:
        name = (attrs.get("name") or attrs.get("property") or "").lower().strip()
        if not name:
            return
        mapped = _OG_NAMES.get(name) or _TWITTER_NAMES.get(name)
        if mapped is not None:
            if mapped in self._values:
                return
            key: str | None = mapped
        elif name in {"description", "author", "charset"}:
            if name in self._values:
                return
            key = name
        elif name == "lang":
            # <html lang> takes precedence; resolved in result().
            if self._meta_lang is not None:
                return
            key = None
        else:
            return
        content = self._bounded_attr(attrs.get("content") or "")
        if not content:
            return
        if key is None:
            self._meta_lang = content
        else:
            self._values[key] = content

    def merge_metadata(self, metadata: dict[str, str]) -> None:
        self._values.update(metadata)

    def result(self) -> dict[str, str]:
        metadata: dict[str, str] = dict(self._values)
        if self._html_lang:
            metadata["language"] = self._html_lang
        elif self._meta_lang and "language" not in metadata:
            metadata["language"] = self._meta_lang
        if self._canonical is not None:
            canonical = self._resolve(self._canonical, HostPolicy.unrestricted())
            if canonical is not None:
                metadata["canonical_url"] = canonical
        if self._favicon is not None:
            favicon = self._resolve(self._favicon, HostPolicy.unrestricted())
            if favicon is not None:
                metadata["favicon"] = favicon
        if self._hreflang is not None:
            metadata["hreflang"] = self._hreflang
        if len(self._json_ld) == 1:
            metadata["json_ld"] = self._json_ld[0]
        elif len(self._json_ld) > 1:
            metadata["json_ld"] = "\n".join(self._json_ld)
        title = self._title.result()
        if title:
            metadata["title"] = title
        return {
            key: (
                redact_url(value, keep_fragment=True, sink=NameSink.CALLER_VISIBLE)
                if key in _URL_METADATA_KEYS
                else value
            )
            for key, value in metadata.items()
        }
