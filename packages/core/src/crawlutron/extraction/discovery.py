"""Link, JS-endpoint and pagination discovery delegated to crawlutron_extract.

``DiscoveredLink`` stays core's public type, constructed from the package's
``LinkRecord``. Text normalisation lives here too (the gate-sanctioned owner).
"""

from __future__ import annotations

import logging
from dataclasses import replace as _replace
from typing import TypedDict, cast, get_type_hints

from crawlutron.extraction.trees import html_diagnostics, parse_html_tree
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.json_value import JsonValue
from crawlutron.models.page_metadata import PageMetadata
from crawlutron.safety.json_safe import ParseRefused, parse_json
from crawlutron_extract import Extraction, Quality
from crawlutron_extract import (
    detect_pagination as _package_detect_pagination,
)
from crawlutron_extract import (
    extract_discovered_links as _package_extract_discovered_links,
)
from crawlutron_extract import (
    extract_js_endpoints as _package_extract_js_endpoints,
)
from crawlutron_extract.limits import ExtractLimits
from crawlutron_extract.links import LinkRecord
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_url

_logger = logging.getLogger(__name__)

#: JSON-LD comes from attacker-controlled HTML; a deep nest is a malformed document.
_JSON_LD_MAX_DEPTH = 16


class PostFetchDiscovery(TypedDict):
    """The post-fetch discovery envelope: one parse's products, declared
    once at the producer. A consumer that reads a key the producer stopped
    selecting is now a type error, not a silent None.
    """

    diagnostics: dict[str, JsonValue]
    discovered_links: list[DiscoveredLink]
    discovered_link_count: int
    discovered_links_truncated: bool
    js_endpoints: list[dict[str, str]]
    next_page_url: NormalizedUrl | None
    llm_metadata: PageMetadata | None


def _build_field_types() -> dict[str, type | tuple[type, ...]]:
    """Derive each PageMetadata field's admitted type once, at import time."""
    field_types: dict[str, type | tuple[type, ...]] = {}
    for _field, _hint in get_type_hints(PageMetadata).items():
        if _hint is JsonValue:
            field_types[_field] = _JSON_MEMBERSHIP
            continue
        field_types[_field] = _hint
    return field_types


#: The batch shaper's membership set for JSON-valued PageMetadata fields.
_JSON_MEMBERSHIP = (type(None), bool, int, float, str, list, dict)

_FIELD_TYPES = _build_field_types()


def extract_carried_metadata(value: object) -> PageMetadata:
    """Admit unproven metadata into :class:`PageMetadata` field by field."""
    if not isinstance(value, dict):
        return {}
    admitted = {
        key: item
        for key, item in value.items()
        if (expected := _FIELD_TYPES.get(key)) is not None and isinstance(item, expected)
    }
    return cast(PageMetadata, admitted)


def _reported_refusal(extraction: Extraction) -> None:
    """Name a refused metadata parse: its ``refusal`` key is not a PageMetadata field."""
    if extraction.quality is Quality.FAILED and extraction.flags:
        _logger.warning("HTML metadata refused: %s", ", ".join(extraction.flags))


def page_metadata_from_extraction(extraction: Extraction, url: NormalizedUrl | None) -> PageMetadata:
    """Turn one extraction's raw metadata into admitted :class:`PageMetadata`.

    JSON-LD gets the depth bound and a newline split for multiple blocks; a
    refused extraction reports its flags once.
    """
    metadata: dict[str, object] = {"source_url": url.raw if url is not None else ""}
    _reported_refusal(extraction)
    metadata.update(extraction.metadata)
    raw_json_ld = metadata.get("json_ld")
    if isinstance(raw_json_ld, str):
        try:
            metadata["json_ld"] = parse_json(raw_json_ld, expected=(dict, list), max_depth=_JSON_LD_MAX_DEPTH)
        except ParseRefused:
            # The package joins multiple blocks with "\n"; parse each as a document.
            blocks = [block for block in raw_json_ld.split("\n") if block.strip()]
            parsed: list[object] = []
            ok = True
            for block in blocks:
                try:
                    parsed.append(parse_json(block, expected=(dict, list), max_depth=_JSON_LD_MAX_DEPTH))
                except ParseRefused:
                    ok = False
                    break
            if ok and len(blocks) > 1:
                metadata["json_ld"] = parsed
            elif ok and len(blocks) == 1:
                metadata["json_ld"] = parsed[0]
            else:
                metadata.pop("json_ld", None)
    return extract_carried_metadata(metadata)


def normalized_extraction(extracted) -> tuple[str, str | None]:
    """The ``(text, markdown)`` an extractor result contributes to a crawl
    result: ``or ""`` keeps an extractor's ``None`` text off a result.
    """
    return extracted.text or "", extracted.markdown


def _link_record_to_discovered_link(record: LinkRecord, source_url: NormalizedUrl) -> DiscoveredLink:
    """Build core's public ``DiscoveredLink`` from the package's ``LinkRecord``."""
    return DiscoveredLink(
        url=record.raw_href,
        normalized_url=record.normalized_url,
        text=record.text,
        rel=list(record.rel),
        source_url=source_url,
        host=record.normalized_url.host,
        is_same_host=record.is_same_host,
        no_text=record.no_text,
    )


def extract_discovered_links(
    html: str | None,
    source_url: NormalizedUrl | None,
    *,
    max_links: int = 250,
    tree: object = None,
) -> tuple[list[DiscoveredLink], int, bool]:
    """Admitted links: package admission + cap, translated into core's type."""
    if not html or source_url is None:
        return [], 0, False
    # Admit every unique link (no effective cap) so ``count`` reflects total
    # unique admitted before the cap; the returned list is capped at max_links.
    all_records, _refused = _package_extract_discovered_links(
        html, source_url, limits=_replace(ExtractLimits(), max_links=10**9), tree=tree
    )
    links = [_link_record_to_discovered_link(r, source_url) for r in all_records[:max_links]]
    count = len(all_records)
    return links, count, count > len(links)


def extract_js_endpoints(
    html: str | None,
    source_url: NormalizedUrl | None = None,
    *,
    host_policy: HostPolicy,
) -> list[dict[str, str]]:
    """Client-side API endpoints from JavaScript, resolved against source_url,
    then re-admitted through the caller's host policy before the URLs return.
    """
    if not html:
        return []
    urls = _package_extract_js_endpoints(html, source_url, limits=ExtractLimits())
    endpoints: list[dict[str, str]] = []
    for url in urls:
        admitted = admit_or_none(url.raw, policy=host_policy)
        if admitted is not None:
            shown = redact_url(admitted.raw, sink=NameSink.CALLER_VISIBLE)
            endpoints.append({"url": shown})
    return endpoints


def extract_post_fetch_discovery(
    html: str | None,
    final_url: NormalizedUrl | None,
    *,
    js_base_url: NormalizedUrl | None = None,
    max_links: int = 250,
    include_diagnostics: bool = False,
    include_links: bool = False,
    include_js_endpoints: bool = False,
    llm_metadata: PageMetadata | None = None,
    host_policy: HostPolicy,
) -> PostFetchDiscovery:
    """Sync post-fetch discovery delegated to crawlutron_extract."""
    envelope: PostFetchDiscovery = {
        "diagnostics": {},
        "discovered_links": [],
        "discovered_link_count": 0,
        "discovered_links_truncated": False,
        "js_endpoints": [],
        "next_page_url": None,
        "llm_metadata": llm_metadata,
    }
    # One composed parse shared by diagnostics, links, and pagination; js_endpoints
    # is a regex, no parse. Truncated DOM falls back to uncapped raw-html parsing.
    tree, _truncated = parse_html_tree(html) if html else (None, False)
    _links_tree = None if _truncated else tree
    if include_diagnostics:
        envelope["diagnostics"] = (
            cast(
                "dict[str, JsonValue]",
                html_diagnostics(html, final_url, tree=tree, limits=ExtractLimits()),
            )
            if html
            else {}
        )
    if include_links:
        links, count, truncated = extract_discovered_links(
            html, final_url, max_links=max_links, tree=_links_tree
        )
        envelope["discovered_links"] = links
        envelope["discovered_link_count"] = count
        envelope["discovered_links_truncated"] = truncated
    if include_js_endpoints:
        envelope["js_endpoints"] = extract_js_endpoints(
            html, js_base_url if js_base_url is not None else final_url, host_policy=host_policy
        )
    envelope["next_page_url"] = (
        _package_detect_pagination(html, final_url, tree=_links_tree) if html else None
    )
    return envelope
