"""Process-scope ownership of the four lifespan maintenance sweeps."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from crawlutron.storage.result_store import CrawlSpillStore
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, ScopeRefused, TaskScope

if TYPE_CHECKING:
    from fastapi import FastAPI

    from crawlutron.config.settings import CrawlerSettings

logger = logging.getLogger(__name__)

SWEEP_STOP_GRACE_SECONDS = 5.0


def shutdown_budget_seconds() -> float:
    """Worst-case teardown the container stop grace must cover.

    Sweeps stop, then the runner drain, then one webhook drain; compose's
    stop_grace_period is pinned against this by the suite.
    """
    from crawlutron.service.job_lifecycle import SHUTDOWN_DRAIN_BUDGET_SECONDS
    from crawlutron.service.webhooks import webhook_drain_deadline_seconds

    return SWEEP_STOP_GRACE_SECONDS + SHUTDOWN_DRAIN_BUDGET_SECONDS + webhook_drain_deadline_seconds()


async def start_sweeps(app: FastAPI, settings: CrawlerSettings, shutdown_event: asyncio.Event) -> TaskScope:
    """Spawn the four sweeps under one process scope; keep task attrs for readers."""
    spill_store = _required_spill_store(app.state)  # fail-closed before spawning anything
    from crawlutron.service import job_runner
    from crawlutron.service.cache_sweep import sweep_cache_forever
    from crawlutron.service.retention_sweep import sweep_retention_forever
    from crawlutron.service.spill_sweep import sweep_spills_forever
    from crawlutron.service.watch_sweep import sweep_watches_forever
    from safe_url.host_policy import HostPolicy

    scope = TaskScope.process(
        registry=NamedRegistry("process:sweeps", Count(4), Duration(0.25)),
        grace=Grace(SWEEP_STOP_GRACE_SECONDS),
    )
    app.state.sweep_scope = scope
    app.state.cache_maintenance_task = (await scope.spawn(lambda: sweep_cache_forever(shutdown_event))).task
    ttl = app.state.result_store.ttl_seconds
    app.state.spill_maintenance_task = (
        await scope.spawn(
            lambda: sweep_spills_forever(
                app.state.spill_store, shutdown_event=shutdown_event, max_age_seconds=ttl
            )
        )
    ).task
    app.state.retention_sweep_task = (
        await scope.spawn(
            lambda: sweep_retention_forever(
                app.state.job_store,
                app.state.result_store,
                shutdown_event,
                settings=settings,
                start_runner=job_runner.start_job,
                grace_seconds=settings.retention_sweep_grace_seconds,
                terminal_retention_seconds=settings.terminal_job_retention_seconds,
            )
        )
    ).task
    app.state.watch_sweep_task = (
        await scope.spawn(
            lambda: sweep_watches_forever(
                app.state.watch_store,
                host_policy=HostPolicy.from_settings(settings),
                settings=settings,
                shutdown_event=shutdown_event,
                spill_store=spill_store,
                key_store=app.state.caller_key_store,
                concurrency_tracker=app.state.concurrency_tracker,
                job_store=app.state.job_store,
            )
        )
    ).task
    return scope


def _required_spill_store(state) -> CrawlSpillStore:
    """Fail-closed: the watch sweep's shared store must be wired on app.state.
    Names the wiring site so a missing store is loud at startup, not silent per
    check."""
    store = getattr(state, "spill_store", None)
    if store is None:
        raise RuntimeError(
            "sweep_lifecycle.start_sweeps: app.state.spill_store not wired; "
            "the watch sweep requires a shared spill store"
        )
    return store


async def stop_sweeps(scope: TaskScope) -> None:
    """Cancel and await every sweep through the door before stores close."""
    try:
        await scope.__aexit__(None, None, None)
    except ScopeRefused as refused:
        logger.warning("sweep_stop_refused", extra={"reason": refused.reason.value})
