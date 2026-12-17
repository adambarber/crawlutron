"""App-lifespan retention sweep: shared stores reclaimed on the tick, a raising
tick never ends the loop, and the lifespan starts and drains the sweep task.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import closing

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service import job_runner, retention_sweep
from tests._app_factory import wired_app
from tests._retention_sweep_support import (
    assert_lifespan_sweep_task,
    stores,
    sweep_reclaims_tombstone_and_expired_result,
)


async def _run_sweep(job_store, result_store, stop, caplog) -> None:
    with caplog.at_level("ERROR", logger="crawlutron.service.retention_sweep"):
        await asyncio.wait_for(
            retention_sweep.sweep_retention_forever(
                job_store,
                result_store,
                shutdown_event=stop,
                settings=CrawlerSettings.from_mapping({}),
                start_runner=job_runner.start_job,
                interval_seconds=0.0,
            ),
            timeout=30,
        )


class TestRetentionSweepTick:
    def test_the_tick_reclaims_a_past_grace_tombstone_and_an_expired_result(self, tmp_path):
        sweep_reclaims_tombstone_and_expired_result(tmp_path)


class TestRetentionSweepLoop:
    async def test_the_pass_runs_on_the_store_executor(self, monkeypatch, caplog, tmp_path):
        job_store, result_store = stores(tmp_path)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        names: list[str] = []

        def recording_pass(*args, **kwargs):
            names.append(threading.current_thread().name)
            loop.call_soon_threadsafe(stop.set)
            return 0

        monkeypatch.setattr(retention_sweep, "retention_maintenance_once", recording_pass)
        try:
            await _run_sweep(job_store, result_store, stop, caplog)
        finally:
            job_store.close()
            result_store.close()

        assert names and names[0].startswith("coordination-store"), (
            f"the retention pass ran on {names}, not the dedicated store executor"
        )

    async def test_a_busy_checkpoint_is_logged_as_a_failed_pass(self, monkeypatch, caplog, tmp_path):
        job_store, result_store = stores(tmp_path)
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        try:
            await job_store.acreate("http://example.com/", {})
            job_store._conn.execute("PRAGMA busy_timeout=0")
            real_pass = retention_sweep.retention_maintenance_once

            def busy_pass(*args, **kwargs):
                try:
                    return real_pass(*args, **kwargs)
                finally:
                    loop.call_soon_threadsafe(stop.set)

            monkeypatch.setattr(retention_sweep, "retention_maintenance_once", busy_pass)
            with closing(sqlite3.connect(job_store.db_path)) as reader:
                reader.execute("BEGIN")
                reader.execute("SELECT count(*) FROM crawl_jobs").fetchone()
                try:
                    await _run_sweep(job_store, result_store, stop, caplog)
                finally:
                    reader.execute("ROLLBACK")
            records = [r for r in caplog.records if r.message == "retention_maintenance_pass_failed"]
            assert records, "a busy checkpoint must surface as a failed maintenance pass"
            traceback = " ".join(str(r.__dict__.get("traceback", "")) for r in records)
            assert "StorageBusy" in traceback and "busy=1" in traceback, traceback
        finally:
            job_store.close()
            result_store.close()

    async def test_a_raising_tick_does_not_end_the_loop(self, monkeypatch, caplog, tmp_path):
        job_store, result_store = stores(tmp_path)
        try:
            calls: list[int] = []
            stop = asyncio.Event()

            def _tick(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("sweep exploded")
                stop.set()

            monkeypatch.setattr(retention_sweep, "retention_maintenance_once", _tick)
            await _run_sweep(job_store, result_store, stop, caplog)

            assert len(calls) == 2, "the loop must survive a raising tick and run the next one"
            assert any("retention_maintenance_pass_failed" in r.message for r in caplog.records)
        finally:
            job_store.close()
            result_store.close()


class TestRetentionSweepWiring:
    def _wired_app(self, monkeypatch, tmp_path):
        return wired_app(monkeypatch, tmp_path)

    async def test_the_lifespan_starts_and_drains_the_retention_sweep_task(self, monkeypatch, tmp_path):
        app = self._wired_app(monkeypatch, tmp_path)
        await assert_lifespan_sweep_task(app, "retention_sweep_task", "retention sweep")

    async def test_the_retention_sweep_sweeps_the_shared_job_store(self, monkeypatch, tmp_path):
        from crawlutron.service import retention_sweep

        app = self._wired_app(monkeypatch, tmp_path)
        swept: list[tuple[object, object]] = []
        real_sweep = retention_sweep.sweep_retention_forever

        async def recording_sweep(job_store, result_store, shutdown_event, **kwargs):
            swept.append((job_store, result_store))
            return await real_sweep(job_store, result_store, shutdown_event=shutdown_event, **kwargs)

        monkeypatch.setattr(retention_sweep, "sweep_retention_forever", recording_sweep)

        async with app.router.lifespan_context(app):
            await asyncio.sleep(0)
            app.state.shutdown_event.set()
            await asyncio.wait_for(app.state.retention_sweep_task, timeout=10)

        assert swept and swept[0][0] is app.state.job_store, (
            "the sweep must run against the shared job store production writes to"
        )
        assert swept[0][1] is app.state.result_store, (
            "the sweep must run against the shared result store production writes to"
        )
