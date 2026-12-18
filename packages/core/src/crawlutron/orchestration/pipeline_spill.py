"""Request-pipeline spill delivery: per-page writes and named delivery failures."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.policy_manifest import PolicyDecisionLog
from crawlutron.orchestration.admission_stall import spill_result, undispatched_result
from crawlutron_admit import IdleReason

if TYPE_CHECKING:
    from crawlutron.models.crawl_task import CrawlTask
    from crawlutron.storage.spill_store import CrawlSpillStore


class SpillState(Protocol):
    """The pipeline-state fields spill delivery reads and records."""

    spill: CrawlSpillStore | None
    request_id: str
    include_html: bool
    include_text: bool
    spill_max_payload_bytes: int | None
    delivery_failures: list[int]
    decisions: PolicyDecisionLog


def record_delivery_failure(state: SpillState, index: int) -> None:
    """Record one unspilled submission index once, preserving order."""
    if index not in state.delivery_failures:
        state.delivery_failures.append(index)


async def spill_one(
    state: SpillState,
    index: int,
    result: EngineCrawlResult,
    *,
    record_failure: bool = False,
) -> None:
    """One page result to the crawl's spill rows through the shared door."""
    await spill_result(
        state.spill,
        state.request_id,
        index,
        result,
        include_html=state.include_html,
        include_text=state.include_text,
        max_payload_bytes=state.spill_max_payload_bytes,
        delivery_failures=state.delivery_failures if record_failure else None,
    )


async def report_undispatched(
    state: SpillState,
    remaining: list[CrawlTask],
    reason: IdleReason | None,
) -> None:
    """Report every page a batch never dispatched, naming what stopped it."""
    for job in remaining:
        state.decisions.admission_stalled(job.normalized_url.raw)
        await spill_one(state, job.index, undispatched_result(job, reason=reason), record_failure=True)


__all__ = ["SpillState", "record_delivery_failure", "report_undispatched", "spill_one"]
