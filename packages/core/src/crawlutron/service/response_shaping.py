"""Unified response shaping: engine results and render output to unified dicts.

The pure-data mapping lives in :mod:`crawlutron.service.unified_shaping`; this module
keeps the response envelope builders around them."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TypedDict, cast

from crawlutron.delta import DeltaContext, delta_summary_for, removed_entry_keys
from crawlutron.models.crawl_chunking_config import CrawlChunkingConfig
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.policy_manifest import PolicyDecisionLog, PolicyManifest
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.result_record import AnyResult, ProducerEnvelope, RenderEnvelope
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.runtime.logging_config import TRACEBACK, redact_traceback
from crawlutron.service.receipts import ReceiptSigner
from crawlutron.service.unified_shaping import (
    build_unified_result,
    render_result_to_unified,
)
from crawlutron.vocabulary.taxonomy import CrawlClassification
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_with_reason

_logger = logging.getLogger(__name__)


class _WireLink(TypedDict):
    """The wire form of a discovered link: its normalized field is admitted."""

    normalized_url: str


def frontier_link_url(
    link: DiscoveredLink | _WireLink,
    *,
    policy: HostPolicy,
    resolve_against: NormalizedUrl | None = None,
    decisions: PolicyDecisionLog | None = None,
) -> NormalizedUrl | None:
    """The only link field eligible for frontier/visited use: the validated URL.
    Both admitted forms carry a normalized_url, so no nil check belongs here;
    this door only applies the caller's host policy -- never a raw-href fallback.
    """
    if isinstance(link, DiscoveredLink):
        if link.normalized_url.policy == policy:
            return link.normalized_url
        admitted, reason = admit_with_reason(link.normalized_url.raw, policy=policy)
        source_url = link.normalized_url.raw
    else:
        raw = link["normalized_url"]
        source_url = raw
        if resolve_against is None:
            admitted, reason = admit_with_reason(raw, policy=policy)
        else:
            admitted, reason = resolve_against.resolve_with_reason(raw, policy=policy)
    if admitted is None and decisions is not None:
        decisions.denial(source_url, classification=reason)
    return admitted


@dataclass(frozen=True, slots=True)
class EnvelopeOptions:
    """The scalar fields a response envelope carries, beside its shaped results.
    One record instead of the twin six-line builder signatures (a contract edited
    twice); fields stay named and explicit, since a dropped field is silently absent.
    """

    request_id: str = ""
    policy_schema_version: str = ""
    policy_file_sha256: str | None = None
    success: bool = True
    submitted_count: int | None = None
    delta_context: DeltaContext | None = None
    chunking: CrawlChunkingConfig | None = None
    policy_manifest: PolicyManifest | None = None
    delivery_failures: list[int] = field(default_factory=list)
    receipt_signer: ReceiptSigner | None = field(default=None, repr=False)


def _removed_urls(shaped: list[UnifiedCrawlResult], delta_context: DeltaContext | None) -> tuple[str, ...]:
    """Baseline entries this run never answered: the removed set.
    An entry is served when ANY of its identities (normalized or original)
    answered, so an alias spelling cannot report an answered page removed.
    """
    if delta_context is None:
        return ()
    served: set[str] = set()
    for result in shaped:
        if result.normalized_url is not None:
            served.add(result.normalized_url.raw)
        if result.original_url:
            served.add(result.original_url)
    return removed_entry_keys(delta_context.entries, served)


def _response_envelope(
    shaped: list[UnifiedCrawlResult],
    result_count: int,
    options: EnvelopeOptions,
) -> UnifiedCrawlResponse:
    """The one construction of the response envelope: shaped results + every scalar.
    Every UnifiedCrawlResponse field is required, so a new one is passed here;
    result_count is the RAW list length, so a dropped item cannot hide in it.
    """
    return UnifiedCrawlResponse(
        results=shaped,
        request_id=options.request_id,
        policy_schema_version=options.policy_schema_version,
        policy_file_sha256=options.policy_file_sha256,
        success=options.success and not options.delivery_failures,
        submitted_count=(result_count if options.submitted_count is None else options.submitted_count),
        policy_manifest=options.policy_manifest,
        delivery_failures=list(options.delivery_failures),
        delta_summary=delta_summary_for(
            shaped,
            removed_urls=_removed_urls(shaped, options.delta_context),
            delta_requested=options.delta_context is not None,
            degraded_baseline=bool(options.delta_context and options.delta_context.baseline_expired),
        ),
    )


def _adapt_with_delta(
    adapt: Callable[..., UnifiedCrawlResult],
    delta_context: DeltaContext | None,
    chunking: CrawlChunkingConfig | None = None,
) -> Callable[[object], UnifiedCrawlResult]:
    """Wrap ``adapt`` so every per-item shape threads ``delta_context`` and
    ``chunking`` into the result. When both are ``None`` the shaper behaves as
    before (no classification, no chunks, no wire change)."""

    def _adapted(item: object) -> UnifiedCrawlResult:
        return adapt(item, delta_context=delta_context, chunking=chunking)

    return _adapted


def build_unified_crawl_response(
    results: list[EngineCrawlResult],
    *,
    options: EnvelopeOptions | None = None,
    adapt: Callable[[EngineCrawlResult], UnifiedCrawlResult] = build_unified_result,
    delta_context: DeltaContext | None = None,
) -> UnifiedCrawlResponse:
    """Build the unified crawl response from a list of engine-result dicts.
    The async twin is the same contract with shaping off the event loop; both
    hand their options to :func:`_response_envelope`, so the response is decided in one place.
    """
    options = options or EnvelopeOptions()
    if delta_context is not None:
        options = replace(options, delta_context=delta_context)
    return _response_envelope(
        _shape_all(
            results,
            adapt=_adapt_with_delta(adapt, delta_context, options.chunking),
            receipt_signer=options.receipt_signer,
            request_id=options.request_id,
        ),
        len(results),
        options,
    )


def _shape_all[ResultT: AnyResult](
    results: Sequence[ResultT],
    *,
    adapt: Callable[[ResultT], UnifiedCrawlResult],
    receipt_signer: ReceiptSigner | None = None,
    request_id: str = "",
) -> list[UnifiedCrawlResult]:
    """Shape a whole batch in one pass (the worker-thread side), so one malformed
    item degrades to a terminal failure for that item, not the batch.
    ``adapt`` is the required per-item transform, run inside the guard (the caller's shape can't be inferred).
    """
    shaped: list[UnifiedCrawlResult] = []
    for item in results:
        try:
            shaped_result = adapt(item)
        except Exception as error:
            # Log loudly: a bare except used to swallow this, degrade the item to
            # site_error, and leave no trace of which shape failed or why.
            _logger.warning(
                "response shaping failed for one item; degrading it to a terminal failure",
                extra={TRACEBACK: redact_traceback(error)},
            )
            shaped_result = failed_unified_result(item)
        provenance = ProvenanceBlock.from_result(shaped_result)
        update: dict[str, object] = {"provenance": provenance}
        if receipt_signer is not None:
            update["receipt"] = receipt_signer.sign_receipt(receipt_id=request_id, provenance=provenance)
        shaped.append(shaped_result.model_copy(update=update))
    return shaped


def _peek_failed_fields(item: object) -> dict[str, NormalizedUrl | str | None]:
    """Best-effort field reads off whatever arrived at the batch's last guard.
    Reads by ``getattr`` with a default -- the items are dataclasses now -- never
    raising out of the guard, so the parameter stays ``object``, not a pretend type.
    """
    if isinstance(item, NormalizedUrl):
        # A page the batch never answered, held by the runner as an admitted
        # value -- passed as the value, not its text, because this reads attributes.
        return {"normalized_url": item}
    if isinstance(item, str):
        # Text-only means no admitted identity exists: the text is all that is
        # known, and guessing admission here is the hole the value class closes.
        return {"original_url": item}
    try:
        return {
            key: getattr(item, key, None)
            for key in ("normalized_url", "original_url", "url", "final_url", "error")
        }
    except Exception as error:
        _logger.debug(
            "unshapable item refused even best-effort field reads",
            extra={TRACEBACK: redact_traceback(error)},
        )
        return {}


def failed_unified_result(item: object) -> UnifiedCrawlResult:
    """A shape failure becomes a terminal failure for that item, not the batch,
    mirroring the job runner's ``failed += 1`` on a dropped item. Fields that
    need no interpretation are carried through, so the caller still sees which URL failed.
    """
    peeked = _peek_failed_fields(item)

    def _value(key: str) -> NormalizedUrl | None:
        """Best-effort read of a value field: a value, or honestly nothing."""
        candidate = peeked.get(key)
        return candidate if isinstance(candidate, NormalizedUrl) else None

    def _text(*keys: str) -> str:
        """Best-effort read of a text field: text, a value's identity, or empty."""
        for key in keys:
            candidate = peeked.get(key)
            if isinstance(candidate, NormalizedUrl):
                return candidate.raw
            if isinstance(candidate, str) and candidate:
                return candidate
        return ""

    normalized = _value("normalized_url")
    return UnifiedCrawlResult(
        original_url=_text("original_url", "url") or (normalized.raw if normalized is not None else ""),
        normalized_url=normalized,
        final_url=_value("final_url"),
        status=CrawlStatus.failed,
        # site_error is a FAILED_CLASSIFICATIONS member, so its status entry is
        # "failed"; mapping it as unknown_error ("blocked") would disagree.
        classification=CrawlClassification.site_error,
        error=error if isinstance(error := peeked.get("error"), str) and error else "result_shaping_failed",
    )


async def abuild_unified_crawl_response[ResultT: AnyResult](
    results: Sequence[ResultT],
    *,
    options: EnvelopeOptions | None = None,
    adapt: Callable[[ResultT], UnifiedCrawlResult],
    delta_context: DeltaContext | None = None,
) -> UnifiedCrawlResponse:
    """Async :func:`build_unified_crawl_response` for use inside async endpoints.
    Shapes the whole batch in ONE ``to_thread`` offload (per-item fan-out pays N
    Future + dispatch overheads), matching the sync contract; ``adapt`` keeps the per-item guard.
    """
    options = options or EnvelopeOptions()
    if delta_context is not None:
        options = replace(options, delta_context=delta_context)
    shaped = (
        await asyncio.to_thread(
            _shape_all,
            results,
            adapt=_adapt_with_delta(adapt, delta_context, options.chunking),
            receipt_signer=options.receipt_signer,
            request_id=options.request_id,
        )
        if results
        else []
    )
    return _response_envelope(shaped, len(results), options)


def _envelope_options(result: ProducerEnvelope | RenderEnvelope) -> EnvelopeOptions:
    """The three scalar keys, read once for both endpoints.
    This is why the two adapters below share one pair of reads, not two
    hand-written lists: a field added here reaches both endpoints, and a dropped one is silent.
    """
    raw: Mapping[str, object] = cast("Mapping[str, object]", result)
    delivered = raw.get("delivery_failures")
    delivery_failures = (
        [item for item in delivered if isinstance(item, int)] if isinstance(delivered, list) else []
    )
    policy_sha = raw.get("policy_file_sha256")
    return EnvelopeOptions(
        request_id=result["request_id"],
        submitted_count=result["submitted_count"],
        policy_schema_version=result["policy_schema_version"],
        policy_file_sha256=policy_sha if isinstance(policy_sha, str) else None,
        policy_manifest=result.get("policy_manifest"),
        delivery_failures=delivery_failures,
    )


async def _response_from_envelope(
    result: ProducerEnvelope | RenderEnvelope,
    *,
    adapt: Callable[[AnyResult], UnifiedCrawlResult],
    delta_context: DeltaContext | None,
    chunking: CrawlChunkingConfig | None,
    receipt_signer: ReceiptSigner | None,
) -> UnifiedCrawlResponse:
    """Shared adapter body for both producers: one options build reaches both doors."""
    return await abuild_unified_crawl_response(
        result["results"],
        options=replace(_envelope_options(result), chunking=chunking, receipt_signer=receipt_signer),
        adapt=adapt,
        delta_context=delta_context,
    )


async def aunified_response_from_result(
    result: ProducerEnvelope,
    *,
    delta_context: DeltaContext | None = None,
    chunking: CrawlChunkingConfig | None = None,
    receipt_signer: ReceiptSigner | None = None,
) -> UnifiedCrawlResponse:
    """The one adapter from a crawl producer's envelope to the unified response.
    Both wire endpoints read the envelope here, so an envelope field is passed once
    and reaches both (a dropped field is silent). Paired with :func:`arender_response_from_result`.
    """
    return await _response_from_envelope(
        result,
        adapt=cast("Callable[[AnyResult], UnifiedCrawlResult]", build_unified_result),
        delta_context=delta_context,
        chunking=chunking,
        receipt_signer=receipt_signer,
    )


async def arender_response_from_result(
    result: RenderEnvelope,
    *,
    receipt_signer: ReceiptSigner | None = None,
    delta_context: DeltaContext | None = None,
    chunking: CrawlChunkingConfig | None = None,
) -> UnifiedCrawlResponse:
    """:func:`aunified_response_from_result` for the render producer's envelope.
    Same one-adapter-per-shape decision and shared options builder; the per-item
    guard in ``_shape_all`` still degrades one unshapable result to a terminal failure.
    """
    return await _response_from_envelope(
        result,
        adapt=cast("Callable[[AnyResult], UnifiedCrawlResult]", render_result_to_unified),
        delta_context=delta_context,
        chunking=chunking,
        receipt_signer=receipt_signer,
    )


__all__ = [
    "EnvelopeOptions",
    "abuild_unified_crawl_response",
    "arender_response_from_result",
    "aunified_response_from_result",
    "build_unified_crawl_response",
    "failed_unified_result",
    "frontier_link_url",
]
