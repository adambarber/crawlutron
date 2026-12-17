"""Bounds the recursive loop's no-progress stall instead of letting it spin.

Saturation is transient -- the kernel grants its floor -- so this deadline exists
for a POOL exhausted with nothing in flight to release it.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, NamedTuple

from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_task import CrawlTask
from crawlutron.runtime.metrics import MetricsStore
from crawlutron.storage.result_store import CrawlSpillStore
from crawlutron.transport.results import TerminalResult, failed_engine_result
from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_admit import IdleReason

if TYPE_CHECKING:
    from crawlutron.orchestration.recursive import CrawlRun, CrawlState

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


def spill_result(
    spill: CrawlSpillStore | None,
    request_id: str,
    index: int,
    result: EngineCrawlResult,
    *,
    include_html: bool = True,
    include_text: bool = True,
) -> Awaitable[None]:
    """One page result to the crawl's spill rows; a None spill drops it, and
    conditional body stripping is caller policy applied at this single door."""
    if spill is None:
        return _noop()
    payload = result if include_html else replace(result, html=None, text=None)
    if not include_text:
        payload = replace(payload, text=None)
    return spill.aput(request_id, index, payload)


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


async def fail_remaining_frontier(run: CrawlRun, frontier: deque[tuple[int, CrawlTask]]) -> None:
    """Report every frontier URL as an admission-stalled failure.

    The URLs were never dispatched, so dropping them would mask the stall; an
    entry leaves the frontier only after its verdict is written.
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
                    await fail_remaining_frontier(run, state.frontier)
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
    "fail_remaining_frontier",
    "spill_admission_stalled",
    "spill_result",
    "undispatched_result",
]
