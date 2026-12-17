from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from typing import cast, get_type_hints

from crawlutron.delta import DeltaContext, classify_result
from crawlutron.extraction.chunking import chunk_markdown
from crawlutron.models.classification_evidence import ClassificationEvidence, ClassificationEvidenceRecord
from crawlutron.models.content_chunk_response import ContentChunkResponse
from crawlutron.models.content_validators import ContentValidators
from crawlutron.models.crawl_chunking_config import CrawlChunkingConfig
from crawlutron.models.crawl_result import CrawlResult, EngineCrawlResult
from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.crawl_strategy import CrawlStrategy
from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.discovered_link_response import DiscoveredLinkResponse as WireDiscoveredLink
from crawlutron.models.json_value import JsonValue
from crawlutron.models.page_metadata import PageMetadata
from crawlutron.models.page_metadata_response import PageMetadataResponse
from crawlutron.models.serialization import to_dict as _result_to_dict
from crawlutron.models.strategy_attempt import StrategyAttempt
from crawlutron.models.taxonomy import CrawlStrategyName
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.safety.json_safe import ParseRefused, parse_json
from crawlutron.transport.extraction_offload import extract_metadata_off_loop_sync
from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_extract import Extraction, Quality
from safe_url.normalized_url import NormalizedUrl

_logger = logging.getLogger(__name__)

#: The batch shaper is generic over its result shape so ``adapt`` and ``results``
#: agree; browser results with an engine adapter are no longer expressible.
_JSON_MEMBERSHIP = (type(None), bool, int, float, str, list, dict)

#: JSON-LD comes from attacker-controlled HTML; a deep nest is a malformed
#: document, not a payload to allocate.
_JSON_LD_MAX_DEPTH = 16


def _build_field_types() -> dict[str, type | tuple[type, ...]]:
    """Derive each ``PageMetadata`` field's admitted type once, at import time."""
    field_types: dict[str, type | tuple[type, ...]] = {}
    for _field, _hint in get_type_hints(PageMetadata).items():
        if _hint is JsonValue:
            field_types[_field] = _JSON_MEMBERSHIP
            continue
        # PageMetadata hints are concrete types: every hint has zero __args__,
        # so a Union/Optional field revisits this gate on the same change.
        field_types[_field] = _hint
    return field_types


_FIELD_TYPES = _build_field_types()


def extract_carried_metadata(value: object) -> PageMetadata:
    """The one place unproven page metadata becomes :class:`PageMetadata`: the JSON
    from the engine spill is admitted field by field (a junk field drops, the rest
    survives).
    """
    if not isinstance(value, dict):
        return {}
    admitted = {
        key: item
        for key, item in value.items()
        if (expected := _FIELD_TYPES.get(key)) is not None and isinstance(item, expected)
    }
    return cast(PageMetadata, admitted)


def _reported_refusal(extraction: Extraction) -> None:
    """Name a refused metadata parse: its ``refusal`` key is not a PageMetadata field.

    A content-less page is FAILED with no flags and is ordinary; a refusal always
    carries one, so flags separate "nothing to take" from "the parse was cut".
    """
    if extraction.quality is Quality.FAILED and extraction.flags:
        _logger.warning("HTML metadata refused: %s", ", ".join(extraction.flags))


def extract_llm_metadata(html: str, url: NormalizedUrl | None) -> PageMetadata:
    """Extract Page metadata from HTML via one crawlutron_extract pass. The package's
    metadata collector mirrors PageMetadata's key set (title, description, og/twitter
    fields, canonical, favicon, language, json_ld).
    """
    metadata: dict[str, object] = {"source_url": url.raw if url is not None else ""}
    extraction = extract_metadata_off_loop_sync(
        html.encode("utf-8", "replace"), "text/html", url=url.raw if url is not None else None
    )
    _reported_refusal(extraction)
    metadata.update(extraction.metadata)
    raw_json_ld = metadata.get("json_ld")
    if isinstance(raw_json_ld, str):
        try:
            metadata["json_ld"] = parse_json(raw_json_ld, expected=(dict, list), max_depth=_JSON_LD_MAX_DEPTH)
        except ParseRefused:
            # The package joins multiple blocks with "\n"; parse each as a separate document.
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
                # Malformed JSON-LD is skipped, matching the original extractor.
                metadata.pop("json_ld", None)
    return extract_carried_metadata(metadata)


def format_crawl_item(item: EngineCrawlResult) -> tuple[str | None, PageMetadata]:
    """Unified output formatter: ``(markdown, metadata)`` for any result.
    Markdown is emitted only when the record carries it; text never masquerades as
    markdown. Metadata comes from carried ``llm_metadata`` or parsed HTML.
    """
    carried = item.llm_metadata
    url = item.final_url or item.normalized_url
    html = item.html
    markdown = item.markdown
    metadata: PageMetadata = {}
    if isinstance(carried, dict) and carried:
        metadata = extract_carried_metadata(carried)
    elif html and url is not None:
        metadata = extract_llm_metadata(html, url)
    if not markdown:
        return None, metadata
    return markdown, metadata


async def aformat_crawl_item(item: EngineCrawlResult) -> tuple[str | None, PageMetadata]:
    """Async :func:`format_crawl_item`: the whole formatter leaves the loop.
    The fallback tree-reparse would otherwise park the event loop once per item;
    runs the identical sync formatter on a worker thread.
    """
    return await asyncio.to_thread(format_crawl_item, item)


async def abuild_unified_result(
    item: EngineCrawlResult,
    *,
    delta_context: DeltaContext | None = None,
    chunking: CrawlChunkingConfig | None = None,
) -> UnifiedCrawlResult:
    """Async :func:`build_unified_result` (whole mapping off the event loop)."""
    return await asyncio.to_thread(build_unified_result, item, delta_context=delta_context, chunking=chunking)


def _coerce_strategy(value: CrawlStrategyName | None) -> CrawlStrategy | None:
    """The internal strategy literal as the wire enum, or None when none ran.
    No fallback branch: the internal and wire taxonomies are the same set
    (a test asserts it), so an unmapped strategy must not silently become "none attempted".
    """
    return CrawlStrategy(value) if value is not None else None


def _attempt_models(attempts: Sequence[CrawlStrategyAttempt]) -> list[StrategyAttempt]:
    """The per-strategy attempt models, built from the dataclass's own attributes.
    ``from_attributes`` keeps this a conversion the checker can see, not a
    coercion performed on the way into a constructor.
    """
    return [StrategyAttempt.model_validate(attempt, from_attributes=True) for attempt in attempts]


def _link_models(links: Sequence[DiscoveredLink]) -> list[WireDiscoveredLink]:
    """The discovered-link models. See :func:`_attempt_models`."""
    return [WireDiscoveredLink.model_validate(link, from_attributes=True) for link in links]


def _evidence_models(
    evidence: Sequence[ClassificationEvidenceRecord],
) -> list[ClassificationEvidence]:
    """The classification-evidence models.
    The one conversion still taking a raw dict -- the producer still builds
    evidence as plain JSON -- and the honest place to point a future wave.
    """
    return [ClassificationEvidence.model_validate(item) for item in evidence]


def _validator_model(validators: Mapping[str, str]) -> ContentValidators | None:
    """The origin-validator model, or None when the origin supplied none."""
    return ContentValidators.model_validate(validators) if validators else None


def _metadata_response(extracted: PageMetadata) -> PageMetadataResponse:
    """Project an extractor metadata key-set to the wire model, loudly.

    A key the wire model does not declare is an error, never the silent drop the
    ``extra='ignore'`` splat would allow.
    """
    declared = set(PageMetadataResponse.model_fields)
    unknown = set(extracted) - declared
    if unknown:
        raise ValueError(f"unhandled extractor metadata keys: {sorted(unknown)}")
    return PageMetadataResponse(**extracted)


def _chunk_models(
    markdown: str | None,
    item: EngineCrawlResult,
    chunking: CrawlChunkingConfig | None,
) -> tuple[list[ContentChunkResponse] | None, bool | None, int | None]:
    """The wire (chunks, truncated, next_offset) when chunking ran, else all None."""
    if chunking is None or markdown is None:
        return None, None, None
    url = str(item.normalized_url or item.original_url)
    result = chunk_markdown(markdown, url=url)
    chunks = [ContentChunkResponse.model_validate(chunk) for chunk in result.chunks]
    return chunks, result.truncated, result.next_offset


def build_unified_result(
    item: EngineCrawlResult,
    *,
    delta_context: DeltaContext | None = None,
    chunking: CrawlChunkingConfig | None = None,
) -> UnifiedCrawlResult:
    """Map an internal engine result into the unified API response model.
    Carries LLM-friendly ``markdown`` plus full ``diagnostics``; with
    ``delta_context``, each result is baseline-classified with evidence.
    """
    markdown, extracted = format_crawl_item(item)
    url = item.final_url or item.normalized_url
    metadata = _metadata_response(extracted)
    if metadata.source_url is None:
        metadata.source_url = url.raw if url is not None else item.original_url
    delta_classification, delta_evidence = classify_result(item, context=delta_context)
    chunks, chunks_truncated, chunks_next_offset = _chunk_models(markdown, item, chunking)
    return UnifiedCrawlResult(
        original_url=item.original_url,
        normalized_url=item.normalized_url,
        final_url=item.final_url,
        # No fallback branch: the internal and wire taxonomies are the same set, and
        # the engine constructor already refuses a value outside its declared Literal.
        status=CrawlStatus(item.status),
        classification=CrawlClassification(item.classification),
        selected_strategy=_coerce_strategy(item.selected_strategy),
        attempted_strategies=_attempt_models(item.attempted_strategies),
        error=item.error,
        markdown=markdown,
        metadata=metadata,
        html=item.html,
        text=item.text,
        quality_score=item.quality_score,
        classification_evidence=_evidence_models(item.classification_evidence),
        http_status=item.http_status,
        headers=dict(item.headers),
        content_type=item.content_type,
        extraction_method=item.extraction_method,
        # to_dict is a declared dict[str, JsonValue] producer; this cast names
        # that proven boundary — it asserts nothing new.
        diagnostics=cast(dict[str, JsonValue], _result_to_dict(item).get("diagnostics", {})),
        discovered_link_count=item.discovered_link_count,
        discovered_links_truncated=item.discovered_links_truncated,
        discovered_links=_link_models(item.discovered_links),
        next_page_url=item.next_page_url,
        validators=_validator_model(item.validators),
        delta_classification=delta_classification,
        delta_evidence=delta_evidence,
        chunks=chunks,
        chunks_truncated=chunks_truncated,
        chunks_next_offset=chunks_next_offset,
    )


#: Browser metadata keys the wire model carries in a declared field, read from
#: ``diagnostics``; with the pair above, a new worker key maps by default, not away.
_RENDER_METADATA_AS_MODEL_FIELD = frozenset({"title"})


_RENDER_METADATA_AS_TOP_LEVEL = frozenset({"extraction_method"})


def _json_str(value: JsonValue | None) -> str | None:
    """A JSON value narrowed to the string the wire field declares; else None."""
    return value if isinstance(value, str) else None


def _render_diagnostics(metadata: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """What the browser worker's ``metadata`` becomes on the render wire.
    Every key survives: the two carried in a declared field are read out, the rest
    pass through unchanged, so a new worker key lands in diagnostics by default.
    """
    diagnostics: dict[str, JsonValue] = {
        key: value
        for key, value in metadata.items()
        if key not in _RENDER_METADATA_AS_MODEL_FIELD | _RENDER_METADATA_AS_TOP_LEVEL
    }
    diagnostics["browser_profile"] = diagnostics.get("browser_profile") or {}
    return diagnostics


def render_result_to_unified(
    item: CrawlResult,
    *,
    delta_context: DeltaContext | None = None,
    chunking: CrawlChunkingConfig | None = None,
) -> UnifiedCrawlResult:
    """Adapt a browser ``CrawlResult`` into the unified result model.
    Returns the model, not a dict (the constructor names the field set). Not
    delta-classified: no validators, no integer status; symmetry parameter.
    """
    metadata = item.metadata
    status = CrawlStatus(item.status)
    classification = CrawlClassification(item.classification)
    selected_strategy = _coerce_strategy(item.selected_strategy)
    return UnifiedCrawlResult(
        # The render funnel stamps every request-produced result with the caller's
        # submitted text, so the wire key means the same thing at both doors.
        original_url=item.original_url if item.original_url is not None else item.url.raw,
        normalized_url=item.url,
        final_url=item.final_url,
        status=status,
        classification=classification,
        selected_strategy=selected_strategy,
        attempted_strategies=[
            StrategyAttempt(
                strategy=selected_strategy,
                status=status,
                classification=classification,
                http_status=None,
                content_type=None,
                elapsed_ms=item.elapsed_ms,
                error=item.error,
            )
        ],
        error=item.error,
        metadata=PageMetadataResponse(title=_json_str(metadata.get("title")), source_url=item.url.raw),
        html=item.html,
        text=item.text,
        quality_score=1.0 if item.status == "success" else 0.0,
        extraction_method=_json_str(metadata.get("extraction_method")),
        diagnostics=_render_diagnostics(metadata),
        # The browser worker surfaces no origin validators: the field is typed
        # ``ContentValidators | None``, so the adapter constructs the model.
        validators=None,
        # Render results carry no extracted markdown, so chunking has nothing to split.
        chunks=None,
    )


__all__ = [
    "abuild_unified_result",
    "aformat_crawl_item",
    "build_unified_result",
    "extract_carried_metadata",
    "extract_llm_metadata",
    "format_crawl_item",
    "render_result_to_unified",
]
