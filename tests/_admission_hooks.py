"""The admission doors, held open: a store insert that reports and parks on demand.

The insert's transaction is the admit decision, so a parked insert is the one state a
count-once row must observe.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStore
from crawlutron.storage.job_store_admission import RowAdmission

__all__ = ["parked_create", "parked_insert"]


def parked_insert(
    store: JobStore,
    *,
    before: Callable[[], None] | None = None,
    park: Callable[[], Awaitable[None]] | None = None,
    observe: Callable[[CrawlJobState], None] | None = None,
    after: Callable[[CrawlJobState], Awaitable[None]] | None = None,
) -> Callable[..., Awaitable[CrawlJobState]]:
    """The async door's insert, reporting each committed row and holding it when asked.

    ``before``/``park`` run ahead of the write and ``observe``/``after`` behind it: the
    insert's own transaction is the admit window, so both sides are observable.
    """
    write_row = store.acreate_single_shot

    async def _insert(
        job_id: str,
        root_url: str,
        policy: CrawlPolicy | dict[str, JsonValue],
        *,
        owner: str = "",
        frontier: list[FrontierEntry] | None = None,
        admission: RowAdmission | None = None,
    ) -> CrawlJobState:
        if before is not None:
            before()
        if park is not None:
            await park()
        job = await write_row(job_id, root_url, policy, owner=owner, frontier=frontier, admission=admission)
        if observe is not None:
            observe(job)
        if after is not None:
            await after(job)
        return job

    return _insert


def parked_create(
    store: JobStore,
    *,
    before: Callable[[], None] | None = None,
    park: Callable[[], Awaitable[None]] | None = None,
    observe: Callable[[CrawlJobState], None] | None = None,
    after: Callable[[CrawlJobState], Awaitable[None]] | None = None,
) -> Callable[..., Awaitable[CrawlJobState]]:
    """The whole-site door's insert, reporting each committed row and holding it when asked."""
    write_job = store.acreate

    async def _create(
        root_url: str,
        policy: CrawlPolicy | dict[str, JsonValue],
        *,
        owner: str = "",
        job_id: str | None = None,
        admission: RowAdmission | None = None,
    ) -> CrawlJobState:
        if before is not None:
            before()
        if park is not None:
            await park()
        job = await write_job(root_url, policy, owner=owner, job_id=job_id, admission=admission)
        if observe is not None:
            observe(job)
        if after is not None:
            await after(job)
        return job

    return _create
