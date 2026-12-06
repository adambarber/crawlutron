"""A failed startup recovery logs loudly and the service still comes up serving."""

from __future__ import annotations

import asyncio
import logging

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service import job_recovery
from crawlutron.service.job_recovery import recover_and_start_pending_jobs, recover_at_startup
from crawlutron.storage.safe_db import StorageError
from tests._app_factory import wired_app
from tests._policy_factories import job_store as make_job_store


def _never_start(*_args: object, **_kwargs: object) -> asyncio.Task[None]:
    raise AssertionError("an empty table has nothing to start")


class _ErrorRecords(logging.Handler):
    """A private record sink: no other test can cap or redirect this logger."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def test_a_recovery_failure_boots_the_service_degraded(monkeypatch, tmp_path):
    """Recovery is a repair step: its failure must never be a boot failure."""

    async def _boom(*_args, **_kwargs) -> int:
        raise StorageError("job store unreadable at boot")

    monkeypatch.setattr(job_recovery, "recover_and_start_pending_jobs", _boom)
    app = wired_app(monkeypatch, tmp_path)
    sink = _ErrorRecords()
    logger = logging.getLogger("crawlutron.service.job_recovery")
    previous_level = logger.level
    logger.setLevel(logging.ERROR)
    logger.addHandler(sink)
    try:
        async with app.router.lifespan_context(app):
            assert app.state.job_store is not None, "the service is up and serving"
    finally:
        logger.removeHandler(sink)
        logger.setLevel(previous_level)

    failed = [
        record
        for record in sink.records
        if record.getMessage() == "startup_recovery_failed_service_starts_degraded"
    ]
    assert failed, "the recovery failure is logged"
    assert failed[0].exc_info is None, "a raw exc_info tuple is the barrier leak (#1995)"
    assert "Traceback (most recent call last):" in vars(failed[0])["traceback"], "the log has it"


async def test_a_successful_recovery_returns_its_started_count(tmp_path):
    """The guard is a transparent pass-through when the store answers."""
    store = make_job_store(tmp_path / "jobs.db")
    try:
        started = await recover_at_startup(
            store, CrawlerSettings.from_mapping({}), asyncio.Event(), _never_start
        )
    finally:
        store.close()
    assert started == 0


async def test_the_unguarded_recovery_surfaces_the_store_error(tmp_path, monkeypatch):
    """Reverse control: the failure the guard absorbs is a real refusal."""

    async def _boom(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        raise StorageError("job store unreadable at boot")

    store = make_job_store(tmp_path / "jobs.db")
    monkeypatch.setattr(store, "alist_jobs", _boom)
    try:
        with pytest.raises(StorageError):
            await recover_and_start_pending_jobs(
                store, CrawlerSettings.from_mapping({}), asyncio.Event(), _never_start
            )
    finally:
        store.close()
