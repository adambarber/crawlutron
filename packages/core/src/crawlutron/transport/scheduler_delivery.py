"""The scheduler's job/result contract and its batch verdict delivery.

Split from ``scheduler.py`` at the file ceiling: the contract is a leaf
(taxonomy only), and delivery is the one place an escape may wait for a batch.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from crawlutron.vocabulary.taxonomy import ResultStatus


class ScheduledJob(Protocol):
    """The structural contract ``DomainScheduler.run`` depends on: the crawl and
    render pipelines submit different job shapes, and the reporting URL is
    deliberately not a member. Members are read-only properties."""

    @property
    def index(self) -> int:
        """Submission order; the key the caller aligns results against."""
        ...

    @property
    def domain(self) -> str:
        """Registrable domain pacing/breakers are scoped to."""
        ...


class SchedulerResult(Protocol):
    """What the domain scheduler reads off a worker's result: ``.status`` and
    ``.elapsed_ms``. A protocol keeps ``run`` generic, and ``elapsed_ms`` is
    declared so a shape without it isn't silently skipped."""

    @property
    def status(self) -> ResultStatus:
        """Terminal status of this job's attempt."""
        ...

    @property
    def elapsed_ms(self) -> int:
        """Milliseconds this attempt took, or 0 when nothing observed it."""
        ...


def escaped_verdict[Job: ScheduledJob, Result: SchedulerResult](
    job: Job,
    outcome: object,
    failed_result: Callable[[Job, Exception], Result],
) -> Result:
    """The verdict for a job whose worker run raised instead of delivering.
    An interruption belongs to the caller -- classified it reads as a transient
    ``network_error`` and re-queues forever -- so it propagates unchanged.
    """
    if isinstance(outcome, Exception):
        return failed_result(job, outcome)
    if isinstance(outcome, BaseException):
        raise outcome
    # Unreachable: a run either delivers a result or raises, so an undelivered
    # job always carries its own raise; None means the two disagree.
    raise AssertionError(f"job {job.index} neither delivered a result nor raised")


async def deliver_verdicts[Job: ScheduledJob, Result: SchedulerResult](
    jobs: list[Job],
    outcomes: list[object],
    deliver: Callable[[int, Result], Awaitable[None]],
    delivered: set[int],
    failed_result: Callable[[Job, Exception], Result],
    escaped: list[BaseException],
) -> None:
    """Deliver every undelivered job's verdict, then surface the first escape.

    An interrupted job is the caller's, not a page verdict, but it may not
    starve a sibling's envelope: it joins ``escaped`` and waits for the batch.
    """
    for job, outcome in zip(jobs, outcomes, strict=True):
        if job.index in delivered:
            continue
        try:
            verdict = escaped_verdict(job, outcome, failed_result)
        except BaseException as error:
            escaped.append(error)
            continue
        await deliver(job.index, verdict)
    if escaped:
        raise escaped[0]
