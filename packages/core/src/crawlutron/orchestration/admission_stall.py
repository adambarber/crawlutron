"""Bounds the recursive loop's no-progress stall instead of letting it spin.

Saturation is transient -- the kernel grants its floor -- so this deadline exists
for a POOL exhausted with nothing in flight to release it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import cache
from typing import TYPE_CHECKING, NamedTuple, cast

from crawlutron.admission.render_options import (
    policy_wants_html,
    policy_wants_markdown,
    policy_wants_text,
)
from crawlutron.extraction.classify import CLASSIFICATION_SIGNATURES, STRONG_CLASSIFICATION_MARKERS
from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_vocabulary import MAX_HEADERS_PER_REQUEST
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_task import CrawlTask
from crawlutron.models.page_metadata import PageMetadata
from crawlutron.models.serialization import to_dict
from crawlutron.runtime.metrics import MetricsStore
from crawlutron.safety.json_safe import dump_json
from crawlutron.storage.spill_store import CrawlSpillStore, PayloadTooLargeError
from crawlutron.transport.content_cache_key import effective_max_content_length
from crawlutron.transport.results import (
    TerminalResult,
    engine_result_from_exception,
    failed_engine_result,
)
from crawlutron.vocabulary.limits import DEFAULT_EXTRACTION_MAX_MARKDOWN, MAX_HEADER_VALUE_BYTES
from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_admit import IdleReason
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none

if TYPE_CHECKING:
    from crawlutron.orchestration.recursive import CrawlRun, CrawlState

_logger = logging.getLogger(__name__)

# How long a recursion tolerates admission making NO progress before it stops.
NO_PROGRESS_STALL_SECONDS: float = 60.0

# Empty-pass backoff under sustained admission contention (e.g. OVERSIZE): bounded
# so a saturated admission yields instead of hot-polling, yet far under the stall bound.
_ZERO_ADMISSION_BACKOFF_SECONDS: float = 0.2

# The retry contract per refusal: OVERSIZE is permanent by construction (no pressure
# scale fits an oversized batch); STALE recovers at the recheck bound.
_RETRYABLE_BY_REFUSAL: dict[IdleReason, bool] = {
    IdleReason.OVERSIZE: False,
    IdleReason.STALE: True,
}


# Wire DiscoveredLink key skeleton; body strings ride page_bytes while repeated
# absolute URL fields are budgeted per link.
_DISCOVERED_LINK_SHAPE_BYTES = len(
    '{"url":"","normalized_url":"","text":"","rel":[],"source_url":"","host":"",'
    '"is_same_host":false,"no_text":false}'
)
_RESULT_URL_CHARS = MAX_HEADER_VALUE_BYTES
_EVIDENCE_SHAPE_BYTES = len('{"classification":"","signature":"","source":"","context":""}')
_OBJECT_ENTRY_SKELETON_CHARS = len(dump_json({"": ""}))


@cache
def _json_escape_chars() -> int:
    """Worst-case serialized width of one code point under dump_json's ensure_ascii.

    An astral code point escapes to a surrogate pair, 12 characters, not six.
    """
    return len(dump_json("\U0010ffff")) - 2


@cache
def _result_skeleton_chars() -> int:
    """Serialized fixed-shape skeleton of one stored result envelope."""
    normalized = cast(
        "NormalizedUrl",
        admit_or_none("https://example.test/", policy=HostPolicy.unrestricted()),
    )
    skeleton = failed_engine_result(
        TerminalResult(
            original_url="",
            normalized_url=normalized,
            strategy=None,
            classification=CrawlClassification.site_error,
            error=CrawlClassification.site_error,
        )
    )
    return len(dump_json({"i": 0, "r": to_dict(skeleton)}))


@cache
def _metadata_key_skeleton_chars() -> int:
    """Serialized key skeleton for every declared page metadata field."""
    return len(dump_json({name: "" for name in PageMetadata.__annotations__}))


def _classification_evidence_budget() -> tuple[int, int]:
    """(structural chars, string chars) ceiling for one classifier evidence record."""
    signatures = [
        *(
            signature
            for _classification, table in (*CLASSIFICATION_SIGNATURES, *STRONG_CLASSIFICATION_MARKERS)
            for signature in table
        ),
    ]
    context_chars = 80 + 120 + max(len(signature) for signature in signatures)
    return _EVIDENCE_SHAPE_BYTES, 3 * MAX_HEADER_VALUE_BYTES + context_chars


def _result_metadata_budget(policy: CrawlPolicy, page_bytes: int) -> tuple[int, int]:
    """Declared per-result (structural, string) ceiling beside the page body allowance."""
    links = policy.limits.max_discovered_links
    metadata_fields = len(PageMetadata.__annotations__) - 1
    evidence_structural, evidence_strings = _classification_evidence_budget()
    structural = (
        links * _DISCOVERED_LINK_SHAPE_BYTES
        + (MAX_HEADERS_PER_REQUEST + 2) * _OBJECT_ENTRY_SKELETON_CHARS
        + evidence_structural
        + _result_skeleton_chars()
        + _metadata_key_skeleton_chars()
    )
    strings = (
        page_bytes
        + links * 3 * _RESULT_URL_CHARS
        + MAX_HEADERS_PER_REQUEST * MAX_HEADER_VALUE_BYTES
        + 2 * MAX_HEADER_VALUE_BYTES
        + metadata_fields * MAX_HEADER_VALUE_BYTES
        + evidence_strings
    )
    return structural, strings


def spill_payload_cap(policy: CrawlPolicy, *, global_concurrency: int | None = None) -> int:
    """Per-page spill byte cap derived from declared bounds and actual JSON escaping."""
    page_bytes = effective_max_content_length(policy.limits, global_concurrency)
    body_strings = 0
    if policy_wants_html(policy):
        body_strings += page_bytes
        if policy_wants_text(policy):
            body_strings += page_bytes
    if policy_wants_markdown(policy):
        body_strings += DEFAULT_EXTRACTION_MAX_MARKDOWN
    structural, metadata_strings = _result_metadata_budget(policy, page_bytes)
    return structural + _json_escape_chars() * (body_strings + metadata_strings)


def _named_payload_refusal(result: EngineCrawlResult, error: PayloadTooLargeError) -> EngineCrawlResult:
    """Route an oversize spill refusal through the shared exception classification chokepoint."""
    normalized = result.normalized_url
    if normalized is None:
        normalized = admit_or_none(result.original_url, policy=HostPolicy.unrestricted())
    if normalized is None:
        raise error
    return engine_result_from_exception(
        error=error,
        original_url=result.original_url,
        normalized_url=normalized,
        strategy=result.selected_strategy,
    )


async def _put_page(
    spill: CrawlSpillStore,
    request_id: str,
    index: int,
    result: EngineCrawlResult,
    max_payload_bytes: int | None,
) -> None:
    """One write to the spill store, passing the derived cap only when supplied."""
    if max_payload_bytes is None:
        await spill.aput(request_id, index, result)
    else:
        await spill.aput(request_id, index, result, max_payload_bytes=max_payload_bytes)


def spill_result(
    spill: CrawlSpillStore | None,
    request_id: str,
    index: int,
    result: EngineCrawlResult,
    *,
    include_html: bool = True,
    include_text: bool = True,
    max_payload_bytes: int | None = None,
    delivery_failures: list[int] | None = None,
) -> Awaitable[None]:
    """One page result to the crawl's spill rows; a None spill drops it, and
    conditional body stripping is caller policy applied at this single door."""
    if spill is None:
        return _noop()
    payload = result if include_html else replace(result, html=None, text=None)
    if not include_text:
        payload = replace(payload, text=None)
    return _spill_with_refusal(spill, request_id, index, payload, max_payload_bytes, delivery_failures)


async def _spill_with_refusal(
    spill: CrawlSpillStore,
    request_id: str,
    index: int,
    payload: EngineCrawlResult,
    max_payload_bytes: int | None,
    delivery_failures: list[int] | None,
) -> None:
    """Spill a page; an oversize refusal lands as a named failed result in place."""
    try:
        try:
            await _put_page(spill, request_id, index, payload, max_payload_bytes)
        except PayloadTooLargeError as error:
            named = _named_payload_refusal(payload, error)
            await _put_page(spill, request_id, index, named, max_payload_bytes)
    except Exception as error:
        if delivery_failures is None:
            raise
        if index not in delivery_failures:
            delivery_failures.append(index)
        _logger.warning(
            "spill_delivery_failed",
            extra={"index": str(index), "error_type": type(error).__name__},
        )


async def _noop() -> None:
    return None


class AdmissionStallGuard:
    """No-progress deadline for one recursive run, on an injected clock.

    ``record_progress`` restarts it; ``stalled`` reports the bound passed.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        no_progress_seconds: float = NO_PROGRESS_STALL_SECONDS,
    ) -> None:
        self._clock = clock
        self._bound = no_progress_seconds
        self._last_progress = clock()

    def record_progress(self) -> None:
        self._last_progress = self._clock()

    def stalled(self) -> bool:
        return self._clock() - self._last_progress >= self._bound


def undispatched_result(job: CrawlTask, *, reason: IdleReason | None = None) -> EngineCrawlResult:
    """The result row for a job admission never dispatched: a named verdict, no attempt."""
    # A bare stall (no named reason) is transient too: a retry can still be admitted.
    retryable = True if reason is None else _RETRYABLE_BY_REFUSAL[reason]
    diagnostics: CrawlDiagnostics = {
        "retryable": retryable,
        "error_code": CrawlClassification.admission_stalled,
    }
    if reason is not None:
        diagnostics["admission_refusal"] = reason.value
    return failed_engine_result(
        TerminalResult(
            original_url=job.original_url,
            normalized_url=job.normalized_url,
            strategy=None,
            classification=CrawlClassification.admission_stalled,
            error=CrawlClassification.admission_stalled,
            diagnostics=diagnostics,
        )
    )


async def report_remaining_frontier(run: CrawlRun, frontier: deque[tuple[int, CrawlTask]]) -> None:
    """Report each remaining frontier URL as admission-stalled and pop it.

    A refused spill write is recorded in delivery_failures while the entry still
    leaves the frontier, so the run drains without hiding the delivery failure.
    """
    while frontier:
        _depth, job = frontier[0]
        await spill_admission_stalled(run, job, reason=None)
        frontier.popleft()


async def spill_admission_stalled(run: CrawlRun, job: CrawlTask, *, reason: IdleReason | None) -> None:
    """One never-dispatched job's result row: the stalled verdict plus who refused it."""
    run.decisions.admission_stalled(job.normalized_url.raw)
    await spill_result(
        run.spill,
        run.request_id,
        job.index,
        undispatched_result(job, reason=reason),
        include_html=run.include_html,
        include_text=run.include_text,
        max_payload_bytes=run.max_spill_payload_bytes,
        delivery_failures=run.delivery_failures,
    )


type _AdmitFn = Callable[[CrawlRun, CrawlState, MetricsStore], Awaitable[list[tuple[int, CrawlTask]]]]
type _CrawlFn = Callable[
    [CrawlRun, list[tuple[int, CrawlTask]]],
    Awaitable[dict[int, EngineCrawlResult] | None],
]
type _CommitFn = Callable[
    [CrawlRun, CrawlState, list[tuple[int, CrawlTask]], dict[int, EngineCrawlResult] | None],
    Awaitable[None],
]


class BatchStages(NamedTuple):
    """The three batch stages, injected so this module imports nothing back."""

    start_runner: _AdmitFn
    crawl_batch: _CrawlFn
    commit_batch: _CommitFn


async def crawl_batches(
    run: CrawlRun,
    state: CrawlState,
    stall_guard: AdmissionStallGuard,
    shutdown_event: asyncio.Event,
    metrics: MetricsStore,
    max_pages: int,
    stages: BatchStages,
) -> None:
    """Drive admission batches until drain / cap / shutdown / admission-stall."""
    while state.frontier and (max_pages <= 0 or state.page_count < max_pages):
        if shutdown_event.is_set():
            return
        page_count_before = state.page_count
        frontier_before = len(state.frontier)
        allowed_jobs = await stages.start_runner(run, state, metrics)
        try:
            if not allowed_jobs and len(state.frontier) < frontier_before:
                # Any shrink without a page is progress: the working set drained
                # (robots refusals, or a terminal dedupe disposition).
                stall_guard.record_progress()
            if not allowed_jobs and stall_guard.stalled():
                if run.spill is not None:
                    await report_remaining_frontier(run, state.frontier)
                return
            if not allowed_jobs:
                # Zero-admission pass: back off meaningfully -- never hot-spin the gates.
                await asyncio.sleep(_ZERO_ADMISSION_BACKOFF_SECONDS)
                continue
            scheduled_results = await stages.crawl_batch(run, allowed_jobs)
            await stages.commit_batch(run, state, allowed_jobs, scheduled_results)
            if state.page_count > page_count_before:
                stall_guard.record_progress()
        finally:
            release = getattr(allowed_jobs, "release_lease", None)
            if release is not None:
                await release()


__all__ = [
    "AdmissionStallGuard",
    "BatchStages",
    "NO_PROGRESS_STALL_SECONDS",
    "crawl_batches",
    "report_remaining_frontier",
    "spill_admission_stalled",
    "spill_payload_cap",
    "spill_result",
    "undispatched_result",
]
