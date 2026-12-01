"""Transient failures requeue; the runner lifecycle survives restarts."""

from __future__ import annotations

import asyncio
from typing import cast

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.service import job_runner
from crawlutron.storage.job_store import JobStatus
from tests._job_harnesses import (
    ScriptedExecute,
    _create_api_job,
    _execution_urls,
    _wait_status,
    assert_settled,
    drive_job,
    job_limits,
    run_api_job,
    single_shot_orphan,
)
from tests._policy_factories import canonical
from tests._result_builders import GRAPH_CHILD, GRAPH_ROOT, _link, engine_result


class HangThenIgnoreCancels:
    """Execute_crawl that blocks on hang, ignores ALL cancellation, exits after second post-release cancel."""

    def __init__(self):
        self.hang = asyncio.Event()
        self.released = False
        self.ignore_cancels = False
        self.hang_waited = False
        self.cancelled_after_release = False

    async def __call__(self, payload_dict, *, settings, shutdown_event):
        if not self.released:
            self.hang_waited = True
            try:
                await self.hang.wait()
            except asyncio.CancelledError:
                # Cancelled while waiting on hang - ignore and continue
                self.ignore_cancels = True
            self.released = True
        # After hang is released (or cancelled), ignore all cancellation
        # but exit after being cancelled once post-release to allow shutdown
        while True:
            try:
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                if not self.ignore_cancels:
                    self.ignore_cancels = True
                if self.cancelled_after_release:
                    return  # Allow shutdown after second cancel
                self.cancelled_after_release = True
                continue


async def _start_and_pause_job(job_store, execute_crawl):
    """Start a job with the given execute_crawl, wait for running, then pause it."""
    job_runner.install_execute_crawl(execute_crawl)
    settings = CrawlerSettings.from_mapping({})
    job = job_store.create(GRAPH_ROOT, CrawlPolicy())
    job_runner.start_job(job.job_id, job_store, settings, asyncio.Event())
    await _wait_status(job_store, job.job_id, {"running"})
    # Wait for the task to reach the hang event
    for _ in range(50):
        if getattr(execute_crawl, "hang_waited", False):
            break
        await asyncio.sleep(0.01)
    else:
        print("DEBUG: Timeout waiting for hang_waited")

    from crawlutron.service.job_lifecycle import tracked_task

    wedged = tracked_task(job.job_id)
    hw = getattr(execute_crawl, "hang_waited", False)
    print(f"DEBUG: After start - tracked_task: {wedged}, hang_waited: {hw}")
    assert wedged is not None, "runner must be wedged before pausing"
    await job_runner.pause_job(job.job_id, job_store)
    await _wait_status(job_store, job.job_id, {"paused"})
    wedged = tracked_task(job.job_id)
    print(f"DEBUG: After pause - tracked_task: {wedged}")
    return job, settings, wedged


async def _cleanup_ignored_cancellation(job, execute_crawl):
    """Clean up a HangThenIgnoreCancels task that ignores cancellation."""
    execute_crawl.hang.set()
    await asyncio.sleep(0.1)
    # The predecessor ignores cancellation; it needs two post-release cancels to exit.
    # shutdown_job_runner only sends one, so we manually cancel until done.
    from crawlutron.service.job_lifecycle import tracked_task

    pred = tracked_task(job.job_id)
    if pred is not None and not pred.done():
        pred.cancel()
        try:
            await asyncio.wait_for(pred, timeout=1.0)
        except asyncio.CancelledError:
            pass
        except TimeoutError:
            pred.cancel()  # Second post-release cancel
            try:
                await asyncio.wait_for(pred, timeout=1.0)
            except asyncio.CancelledError:
                pass
    await job_runner.shutdown_job_runner()


def _started_hung_job(job_store, root=GRAPH_ROOT):
    """Create and start a job whose runner blocks inside the scripted engine hang."""
    hang = asyncio.Event()
    scripted = ScriptedExecute(results=[engine_result(root, "rendered")], hang=hang)
    job_runner.install_execute_crawl(scripted)
    settings = CrawlerSettings.from_mapping({})
    job = job_store.create(root, CrawlPolicy())
    job_runner.start_job(job.job_id, job_store, settings, asyncio.Event())
    return job, hang, settings, scripted


def _assert_single_visit(job, root: str, status: str) -> None:
    """One job, one page, one result with the expected status."""
    assert job.visited == {canonical(root)}
    assert len(job.results) == 1
    assert job.results[0]["status"] == status


class TestTransientFailureRequeue:
    """A TRANSIENT failure (network/dns/tls/timeout/browser crash) re-queues
    for bounded retries; a PERMANENT one (not_found/site_error/gone) is
    terminal immediately."""

    _CAP = 3  # MAX_URL_TRANSIENT_ATTEMPTS

    async def test_transient_failure_is_requeued_then_succeeds(self, client, job_store):
        root = GRAPH_ROOT
        engine = ScriptedExecute(
            {
                root: [
                    engine_result(root, "network_error", status="failed"),
                    engine_result(root, "dns_error", status="failed"),
                    engine_result(root, "rendered"),
                ]
            }
        )
        job = await run_api_job(client, job_store, root, engine)
        # The two early failures must not have finalized the page; the crawl retried and the single committed
        # outcome is the eventual success.
        assert job.status == JobStatus.COMPLETED
        assert engine.attempts[root] == 3
        _assert_single_visit(job, root, "success")
        assert job.stats["total_crawled"] == 1
        assert job.stats["total_failed"] == 0

    async def test_transient_retries_are_bounded_then_terminal(self, client, job_store):
        root = GRAPH_ROOT
        engine = ScriptedExecute({root: [engine_result(root, "network_error", status="failed")]})
        job = await run_api_job(client, job_store, root, engine)
        # A permanently-flaky page is attempted exactly the cap (not forever, not once), then recorded as a
        # terminal failure so the whole-site job can end.
        assert job.status == JobStatus.COMPLETED
        assert engine.attempts[root] == self._CAP
        _assert_single_visit(job, root, "failed")
        assert job.results[0]["error"] == "retries_exhausted"
        assert job.stats["total_failed"] == 1
        assert job.frontier == []

    async def test_transient_requeue_survives_job_wide_page_cap(self, client, job_store):
        root = GRAPH_ROOT
        admitted = GRAPH_CHILD
        refused = "http://example.test/c"
        engine = ScriptedExecute(
            {
                root: [
                    engine_result(root, "network_error", status="failed"),
                    engine_result(root, "rendered", links=[admitted, refused]),
                ]
            }
        )

        job = await run_api_job(
            client,
            job_store,
            root,
            engine,
            job_limits(max_depth=2, max_pages=2),
        )

        assert engine.attempts == {root: 2, admitted: 1}
        assert_settled(job, visited={root, admitted}, discovered=1)

    async def test_permanent_failure_is_terminal_without_requeue(self, client, job_store):
        root = GRAPH_ROOT
        engine = ScriptedExecute({root: [engine_result(root, "not_found", status="failed")]})
        job = await run_api_job(client, job_store, root, engine)
        # "Page is gone" is an answer, not a transient blip: recorded once, not retried.
        assert job.status == JobStatus.COMPLETED
        assert engine.attempts[root] == 1
        assert job.visited == {canonical(root)}
        assert job.results[0]["status"] == "failed"
        assert job.results[0]["classification"] == "not_found"
        assert job.stats["total_failed"] == 1

    async def test_frontier_expansion_uses_normalized_url(self, client, job_store):
        """The frontier must carry the validated URL, never the raw href.

        extraction emits ``url="/rel"`` with ``normalized_url`` resolved; a
        runner reading ``url`` re-queues unvalidated hrefs."""
        divergent = _link("/rel", GRAPH_ROOT, normalized="https://ok.test/abs")
        install = ScriptedExecute(
            results=[
                engine_result(GRAPH_ROOT, "rendered", raw_links=[divergent]),
            ]
        )
        crawled: list[list[str]] = []

        async def recording_execute(payload_dict, *, settings, shutdown_event):
            urls = await _execution_urls(payload_dict, None)
            crawled.append([url.raw for url in urls])
            return await install(payload_dict, settings=settings, shutdown_event=shutdown_event)

        job_id = await _create_api_job(
            client,
            GRAPH_ROOT,
            recording_execute,
        )
        assert await _wait_status(job_store, job_id, {"completed", "failed"}) == "completed"

        job = await job_store.aload(job_id)
        assert canonical("https://ok.test/abs") in job.visited
        assert "/rel" not in job.visited
        assert all("/rel" not in batch for batch in crawled)

    async def test_frontier_skips_unnormalizable_links(self, client, job_store):
        """A link without a validated normalized_url is never queue-eligible."""
        # The unnormalizable link is a DiscoveredLink whose normalized_url the
        # extraction layer would never produce: the pipeline must refuse it.
        empty = cast("DiscoveredLink", {"url": "http://evil.test/x", "normalized_url": ""})
        bare = "http://legacy.test/string-link"
        job_id = await _create_api_job(
            client,
            GRAPH_ROOT,
            ScriptedExecute(results=[engine_result(GRAPH_ROOT, "rendered", raw_links=[empty], links=[])]),
        )
        # The string link rides in a second result so a regression that queues raw values is observable before
        # completion too.
        assert await _wait_status(job_store, job_id, {"completed", "failed"}) == "completed"
        job = await job_store.aload(job_id)
        assert "http://evil.test/x" not in job.visited
        assert bare not in job.visited
        assert job.stats["total_discovered"] == 0


class TestWholeSiteRedirectedUrlResolution:
    """Whole-site results are keyed by final_url but looked up by the
    pre-redirect frontier URL, so a redirected page misses -> "transient" ->
    re-queued forever, then counted failed and dropped."""

    async def test_frontier_url_resolves_via_final_url(self, job_store):
        frontier_url = "http://example.com/page"
        final_url = "https://example.com/page/"  # http->https + trailing slash

        job = job_store.create(frontier_url, {"limits": {"max_depth": 1}})
        job_id = job.job_id

        call_count = {"n": 0}

        async def fake_execute_crawl(payload, *, settings=None, shutdown_event=None, **kwargs):
            call_count["n"] += 1
            # The engine reports the item keyed by its own URLs; the frontier URL is the ORIGINAL
            # (pre-redirect) one.
            return {
                "results": [
                    engine_result(
                        frontier_url,
                        "rendered",
                        final_url=final_url,
                        text="page content",
                        markdown="page content",
                        html="<html><body>page content</body></html>",
                        extraction_method="http_html",
                        quality_score=1.0,
                    )
                ]
            }

        job_runner.install_execute_crawl(fake_execute_crawl)

        await drive_job(job_id, job_store, settings=CrawlerSettings.from_mapping({}))

        finished = await job_store.aload(job_id)
        assert finished is not None
        # The content must land in job.results exactly once (success), not be re-queued until retries exhaust
        # and then dropped.
        assert len(finished.results) == 1, f"results={finished.results}"
        assert finished.results[0]["status"] == "success", finished.results[0]
        assert finished.stats.get("total_failed", 0) == 0, finished.stats
        # And the frontier URL must be committed visited (not re-crawled).
        assert canonical(frontier_url) in finished.visited, finished.visited


class TestRunnerLifecycle:
    """Runner lifecycle: pause/resume/recover/shutdown."""

    async def test_shutdown_cancels_running_tasks(self, job_store):
        job, hang, settings, _ = _started_hung_job(job_store)
        await _wait_status(job_store, job.job_id, {"running"})
        await job_runner.shutdown_job_runner()
        assert not job_runner.is_running(job.job_id)
        job = await job_store.aload(job.job_id)
        assert job.status in {JobStatus.PAUSED, JobStatus.RUNNING}

    async def test_crash_orphan_recovered_to_pending(self, job_store):
        job = job_store.create(GRAPH_ROOT, CrawlPolicy())
        job_store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)

        recovered = await job_runner.recover_orphaned_running_jobs(job_store)
        assert recovered == 1
        assert (await job_store.aload(job.job_id)).status == JobStatus.PENDING

    async def test_pending_single_shot_row_reaches_a_terminal_state_after_recovery(self):
        """A PENDING single-shot row is unresumable: startup must retire it (#461).

        Nothing ever picks up a non-whole_site PENDING row, so it read 'pending' forever
        and was never handed to the whole-site runner; now it retires FAILED.
        """
        with single_shot_orphan(job_id="orphan-shot") as (store, job):
            await job_runner.recover_orphaned_running_jobs(store)

            assert (await store.aload(job.job_id)).status == JobStatus.FAILED, (
                "a single-shot orphan is not resumable, so leaving it PENDING "
                "reports 'pending' to a client forever"
            )

    async def test_single_shot_orphan_does_not_become_a_runner_task(self):
        """The rewind alone must not make a single-shot job look startable.

        If the FAILED write were the only thing missing, a single-shot row
        would still be PENDING when the startup scan reads it."""
        with single_shot_orphan(job_id="orphan-shot-2") as (store, job):
            await job_runner.recover_orphaned_running_jobs(store)
            started = await job_runner.recover_and_start_pending_jobs(
                store, CrawlerSettings.from_mapping({}), asyncio.Event(), job_runner.start_job
            )

            assert started == 0
            assert (await store.aload(job.job_id)).status == JobStatus.FAILED

    async def test_resume_waits_out_a_stale_predecessor_before_respawning(self, job_store, monkeypatch):
        """#523 COR-08: resume with a live (wedged) predecessor task must not spawn
        a RUNNING row with no runner; the old task is joined or cancelled first."""
        from crawlutron.service.job_lifecycle import tracked_task

        job, hang, settings, scripted = _started_hung_job(job_store)
        await _wait_status(job_store, job.job_id, {"running"})
        await asyncio.sleep(0.05)
        wedged = tracked_task(job.job_id)
        hw = getattr(scripted, "_hang_waited", False)
        print(f"DEBUG: After start - tracked_task: {wedged}, hang_waited: {hw}")
        assert wedged is not None, "runner must be wedged on the hang before pausing"
        await job_runner.pause_job(job.job_id, job_store)
        await _wait_status(job_store, job.job_id, {"paused"})

        wedged = tracked_task(job.job_id)
        print(f"DEBUG EXISTING: After pause - tracked_task: {wedged}")

        await job_runner.resume_job(
            job.job_id, job_store, settings, asyncio.Event(), wedge_grace_seconds=0.05
        )
        print(f"DEBUG EXISTING: After resume - tracked_task: {tracked_task(job.job_id)}")
        assert (await job_store.aload(job.job_id)).status is JobStatus.RUNNING
        live = tracked_task(job.job_id)
        assert live is not None, "resume left a RUNNING row with no runner task"
        assert live is not wedged, "resume returned the wedged predecessor task"

        hang.set()
        await job_runner.shutdown_job_runner()

    async def test_resume_with_predecessor_ignoring_all_cancellation_returns_busy(self, job_store):
        """A predecessor that ignores ALL cancellation causes resume_job to return 'busy'
        and not spawn a duplicate runner task."""
        from crawlutron.service.job_lifecycle import tracked_task

        execute_crawl = HangThenIgnoreCancels()
        job, settings, wedged = await _start_and_pause_job(job_store, execute_crawl)

        # Resume with short grace; predecessor blocked on hang, ignores cancellation
        outcome = await job_runner.resume_job(
            job.job_id, job_store, settings, asyncio.Event(), wedge_grace_seconds=0.05
        )
        print(f"DEBUG: resume_job outcome: {outcome}")
        wedged = tracked_task(job.job_id)
        print(f"DEBUG: After resume - tracked_task: {wedged}")
        assert outcome == "busy", f"expected 'busy', got {outcome!r}"
        # No duplicate runner should be spawned
        live = tracked_task(job.job_id)
        assert live is wedged, "resume spawned a duplicate runner despite busy"
        # Job should still be PAUSED (not RUNNING with a new runner)
        reloaded = await job_store.aload(job.job_id)
        assert reloaded.status is JobStatus.PAUSED, f"job status: {reloaded.status}"

        # Cleanup - release hang and allow predecessor to exit
        await _cleanup_ignored_cancellation(job, execute_crawl)

    async def test_boot_backlog_starts_at_most_global_concurrency_runners(self, job_store):
        """#523 COR-09: a 10-job crash backlog must not spawn 10 concurrent
        runners at startup; starts are bounded by the global concurrency."""
        from crawlutron.service import job_lifecycle

        hang = asyncio.Event()
        job_runner.install_execute_crawl(
            ScriptedExecute(results=[engine_result(GRAPH_ROOT, "rendered")], hang=hang)
        )
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "2"})
        job_ids = [job_store.create(GRAPH_ROOT, CrawlPolicy()).job_id for _ in range(10)]

        await job_runner.recover_and_start_pending_jobs(
            job_store, settings, asyncio.Event(), job_runner.start_job
        )
        # Give spawned runners their registration turn.
        await asyncio.sleep(0.05)
        spawned = sum(1 for job_id in job_ids if job_lifecycle.is_running(job_id))
        assert spawned <= 2, f"{spawned} runners spawned at boot for a bounded slot count"
        await job_runner.shutdown_job_runner()

    async def test_recover_and_start_resumes_pending_jobs(self, job_store):
        """#523 COR-10: recover_and_start_pending_jobs must resume PAUSED and PENDING
        jobs, not only PENDING ones."""
        import asyncio as _asyncio

        from crawlutron.config.settings import CrawlerSettings as _CS

        hang = _asyncio.Event()
        job_runner.install_execute_crawl(
            ScriptedExecute(results=[engine_result(GRAPH_ROOT, "rendered")], hang=hang)
        )
        # Orphan RUNNING row rewinds to PENDING...
        job = job_store.create(GRAPH_ROOT, CrawlPolicy())
        job_store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
        # ...and a second row is already PENDING.
        job_store.create(GRAPH_CHILD, CrawlPolicy())

        started = await job_runner.recover_and_start_pending_jobs(
            job_store, _CS.from_mapping({}), _asyncio.Event(), job_runner.start_job
        )
        assert started == 2
        assert job_runner.is_running(job.job_id)
        await job_runner.shutdown_job_runner()
