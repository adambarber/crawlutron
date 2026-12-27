"""Tests for async single-shot crawl jobs."""

import asyncio

from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.runtime.metrics import get_metrics
from crawlutron.service import job_runner
from crawlutron.vocabulary.taxonomy import CrawlClassification
from tests._assertions import (
    accepted_crawl,
    completed_crawl,
    poll_crawl_completion,
    poll_webhook_delivery,
    submit_async_crawl,
    wire_result,
    wire_results,
)
from tests._async_harnesses import crawl_api as _crawl_api
from tests._fetcher_factories import make_crawl_payload
from tests._host_assert import host_of
from tests._job_harnesses import single_shot_job
from tests._policy_factories import canonical
from tests._result_builders import engine_result


def recorded_webhook_posts(monkeypatch):
    """Record only the webhook POSTs; the crawl's own fetches hit the real server."""
    from tests._webhook_doubles import recorded_webhook_posts as shared

    return shared(monkeypatch)


async def _webhook_caller(crawl_api, monkeypatch, *, update_client: bool = True):
    """Record webhook posts and issue caller headers through the shared app."""
    from tests._api_harnesses import issue_agent_key
    from tests._app_factory import service_app

    recorded = recorded_webhook_posts(monkeypatch)
    _secret, _owner, headers = await issue_agent_key(service_app().state.caller_key_store)
    if update_client:
        crawl_api.client.headers.update(headers)
    return recorded, headers


# The client + origin + cleared webhook sink come from the shared fixture, so this module does not re-declare
# the arrangement in a `setup` method. The alias-then-rebind is not ceremony.
crawl_api = _crawl_api


def completed_single_shot_payload(request_id: str = "test-id") -> dict[str, object]:
    """The stored response payload one completed single-shot crawl leaves."""
    result = UnifiedCrawlResult(
        original_url="http://example.com/",
        normalized_url=canonical("http://example.com/"),
        final_url=canonical("http://example.com/"),
        status=CrawlStatus.success,
        classification=CrawlClassification.rendered,
        selected_strategy="HTTP_DECLARED_CRAWLER",
    )
    return UnifiedCrawlResponse(
        request_id=request_id,
        submitted_count=1,
        policy_schema_version="2026-06-23",
        success=True,
        results=[result],
    ).model_dump()


class TestAsyncCrawlApi:
    """Tests for async_mode on /v1/crawl endpoint."""

    async def test_v1_crawl_async_mode_returns_202(self, crawl_api):
        """Async_mode=true returns 202 with request_id and status_url."""
        body = await accepted_crawl(crawl_api.client, crawl_api.payload(async_mode=True))
        assert "request_id" in body
        request_id = body["request_id"]
        assert isinstance(request_id, str)
        assert request_id.startswith("crawl_")
        assert "status_url" in body
        assert body["status_url"] == f"/v1/crawl/{body['request_id']}"
        assert body["webhook_url"] is None

    async def test_v1_crawl_async_mode_over_batch_size_returns_422(self, crawl_api):
        """An oversized batch is rejected at accept-time, never 202'd then failed async."""
        from crawlutron.config.settings import CrawlerSettings

        urls = [f"{crawl_api.base}/{i}" for i in range(CrawlerSettings.from_mapping().max_batch_size + 1)]
        resp = await crawl_api.client.post("/v1/crawl", json={"urls": urls, "async_mode": True})
        assert resp.status_code == 422, resp.text
        assert "batch_size_exceeded" in resp.text

    async def test_v1_crawl_refuses_a_scope_the_crawl_cannot_parse(self, crawl_api):
        """An empty scope used to mean unrestricted, so the 202 door accepted a
        policy whose restriction was silently dropped. A policy the crawl cannot
        honor is refused before acceptance, never 202'd and then ignored."""
        payload = make_crawl_payload(f"{crawl_api.base}/", async_mode=True, policy={"scope": "   "})
        resp = await crawl_api.client.post("/v1/crawl", json=payload)
        assert resp.status_code == 422, resp.text
        assert "scope" in resp.text
        assert "request_id" not in resp.text

    async def test_v1_crawl_rejects_policy_blocked_async_target_before_acceptance(
        self, crawl_api, override_settings
    ):
        from tests._app_factory import service_app

        job_store = service_app().state.job_store

        override_settings(denied_hosts="blocked.test")
        response = await crawl_api.client.post(
            "/v1/crawl",
            # Not the helper server's root: the subject here is a host the policy denies, so the payload names
            # it directly.
            json=make_crawl_payload("https://blocked.test/secret", async_mode=True),
        )

        assert response.status_code == 422
        assert response.json()["code"] == "validation_error"
        assert response.json()["details"]["errors"][0]["msg"] == "host_denied"
        assert not [
            job for job in await job_store.alist_jobs() if host_of(job["root_url"]) == "blocked.test"
        ], "a policy-blocked target created a job"

    async def test_v1_crawl_async_mode_status_url_returns_202_then_200(self, crawl_api):
        """Polling status_url returns 202 (pending) then 200 (completed)."""

        def check_pending(response):
            assert response.status_code == 202, response.text
            data = response.json()
            assert data["code"] == "pending"
            assert "status" in data["details"]

        request_id, response = await submit_async_crawl(
            crawl_api.client,
            crawl_api.payload(async_mode=True),
            message="Timed out waiting for async crawl to complete",
            on_pending=check_pending,
        )
        body = response.json()
        assert isinstance(body, dict)
        assert body["success"] is True
        assert len(wire_results(body)) == 1
        assert wire_result(body)["status"] == "success"

    async def test_single_shot_stats_do_not_fabricate_discovered(self, crawl_api):
        """Single-shot jobs never enqueue a frontier, so ``total_discovered`` is
        undefined -- stats report what happened, never a value equal to crawled
        that conflates two job kinds under one field name.
        """
        from tests._app_factory import service_app

        job_store = service_app().state.job_store

        request_id, _ = await submit_async_crawl(crawl_api.client, crawl_api.payload(async_mode=True))

        row = await job_store.aload(request_id)
        assert row is not None
        assert "total_discovered" not in row.stats
        assert row.stats["total_crawled"] == 1
        assert row.stats["total_failed"] == 0

    async def test_v1_crawl_async_mode_with_webhook_delivers(self, crawl_api, monkeypatch):
        """Async_mode with webhook_url delivers result to webhook on completion."""
        recorded, _headers = await _webhook_caller(crawl_api, monkeypatch)
        resp = await crawl_api.client.post(
            "/v1/crawl",
            json=crawl_api.payload(async_mode=True, webhook_url="https://webhook.example.com/sink"),
        )
        assert resp.status_code == 202, resp.text
        request_id = resp.json()["request_id"]

        delivered = await poll_webhook_delivery(recorded)
        assert delivered["request_id"] == request_id
        assert delivered["success"] is True
        assert len(delivered["results"]) == 1

        # Verify status_url also works after webhook delivery
        status_resp = await crawl_api.client.get(f"/v1/crawl/{request_id}")
        assert status_resp.status_code == 200
        body = status_resp.json()
        assert body["success"] is True

    async def test_v1_crawl_async_mode_results_persisted_in_job_store(self, crawl_api):
        """Async crawl results are persisted in job_store (single source of truth)."""
        request_id, _ = await submit_async_crawl(crawl_api.client, crawl_api.payload(async_mode=True))

        # Verify job exists in job_store with SINGLE_SHOT kind
        from tests._app_factory import service_app

        job_store = service_app().state.job_store

        job = await job_store.aload(request_id)
        assert job is not None, "Job not found in job_store"
        assert job.kind.value == "single_shot"
        assert job.status.value == "completed"
        assert len(job.results) == 1
        assert job.results[0]["request_id"] == request_id

    async def test_v1_crawl_async_mode_404_for_unknown_request_id(self, crawl_api):
        """Status_url returns 404 for unknown request_id."""
        resp = await crawl_api.client.get("/v1/crawl/crawl_unknown123")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"

    async def test_v1_crawl_sync_mode_still_works(self, crawl_api):
        """Default sync mode (async_mode=false) still returns results directly."""
        body = await completed_crawl(crawl_api.client, crawl_api.payload(async_mode=False))
        assert body["success"] is True
        assert len(wire_results(body)) == 1
        assert "request_id" in body

    async def test_v1_crawl_async_changed_since_classifies_the_stored_result(self, crawl_api):
        """The HTTP async /v1/crawl door threads changed_since into the stored result.
        Killer mutant: drop delta_context=delta_context from _admitted_crawl's async call M-reg.
        """
        payload = make_crawl_payload(f"{crawl_api.base}/with_lastmod", async_mode=True)
        payload["changed_since"] = 1_735_689_600.0
        _request_id, response = await submit_async_crawl(crawl_api.client, payload)
        body = response.json()
        assert isinstance(body, dict)
        result = wire_result(body)
        assert result["delta_classification"] == "unchanged"
        evidence = result["delta_evidence"]
        assert isinstance(evidence, dict) and evidence["why"] == "last_modified_not_newer"
        summary = body["delta_summary"]
        assert isinstance(summary, dict) and summary["unchanged"] == 1

    async def test_v1_crawl_async_mode_counts_failed_results(self, crawl_api):
        """Job stats must count failed results, not hardcode zero."""
        from tests._app_factory import service_app

        job_store = service_app().state.job_store

        # One page fetches fine, one 404s (failed).
        request_id, _ = await submit_async_crawl(
            crawl_api.client,
            crawl_api.batch_payload(["/", "/no-such-page-xyz"], async_mode=True),
        )
        job = await job_store.aload(request_id)
        assert job.stats["total_failed"] == 1
        assert job.stats["total_crawled"] == 2

    async def test_single_shot_counts_retry_exhausted_as_failed(self, crawl_api, monkeypatch):
        """A navigation timeout is stored as retry_exhausted; stats must count it."""
        from tests._app_factory import service_app

        async def _execute(*args, **kwargs):
            return {
                "results": [engine_result(f"{crawl_api.base}/", "navigation_timeout")],
                "submitted_count": 1,
                "policy_schema_version": "test",
            }

        monkeypatch.setattr("crawlutron.service.async_crawl_runner.execute_crawl", _execute)
        request_id, _ = await submit_async_crawl(crawl_api.client, crawl_api.payload(async_mode=True))

        job_store = service_app().state.job_store
        job = await job_store.aload(request_id)
        assert job is not None
        assert job.results[0]["results"][0]["status"] == "retry_exhausted"
        assert job.stats["total_failed"] == 1

    async def test_v1_crawl_async_mode_batch_urls(self, crawl_api):
        """Async_mode works with batch urls."""
        request_id, response = await submit_async_crawl(
            crawl_api.client,
            crawl_api.batch_payload(["/", "/page2"], async_mode=True),
            message="Timed out waiting for async batch crawl to complete",
        )
        body = response.json()
        assert body["submitted_count"] == 2
        assert len(body["results"]) == 2

    async def test_v1_crawl_webhook_backward_compat(self, crawl_api, monkeypatch):
        """Webhook_url without async_mode still works (backward compat)."""
        recorded, headers = await _webhook_caller(crawl_api, monkeypatch, update_client=False)
        payload = crawl_api.payload(webhook_url="https://webhook.example.com/sink")
        body = await accepted_crawl(crawl_api.client, payload, headers=headers)
        assert "request_id" in body

        delivered = await poll_webhook_delivery(recorded)
        assert delivered["success"] is True

    async def test_v1_crawl_async_mode_invalid_webhook_rejected(self, crawl_api):
        """Invalid webhook_url is rejected at accept time."""
        resp = await crawl_api.client.post(
            "/v1/crawl",
            json=crawl_api.payload(async_mode=True, webhook_url="not-a-valid-url"),
        )
        assert resp.status_code == 422
        assert resp.json()["code"] == "validation_error"

    async def test_v1_crawl_202_envelope_webhook_url_is_redacted(self, crawl_api, monkeypatch):
        """The 202 accepted envelope echoes the webhook REDACTED: the raw form is a delivery secret and must
        never ride a response body. The target is built past admission (a secret-named query param is
        refused at the door now); the redaction law this test pins is defense-in-depth behind it.
        """
        from crawlutron.models.webhook_target import WebhookTarget
        from safe_url.normalized_url import NormalizedUrl

        recorded, _headers = await _webhook_caller(crawl_api, monkeypatch)
        monkeypatch.setattr(
            WebhookTarget,
            "admit",
            classmethod(lambda cls, url, *, host_policy: cls(target=NormalizedUrl(url, policy=host_policy))),
        )
        resp = await crawl_api.client.post(
            "/v1/crawl",
            json=crawl_api.payload(
                async_mode=True, webhook_url="https://webhook.example.com/sink?token=secret"
            ),
        )
        assert resp.status_code == 202, resp.text
        assert "secret" not in resp.text
        assert "[REDACTED]" in resp.json()["webhook_url"]
        completed = await poll_crawl_completion(crawl_api.client, resp.json()["request_id"])
        assert completed.status_code == 200
        delivered = await poll_webhook_delivery(recorded)
        assert len(recorded) == 1, f"expected exactly one delivered webhook POST, saw {len(recorded)}"
        assert "secret" not in str(delivered), f"delivered body leaked the webhook secret: {delivered}"

    async def test_v1_crawl_http_webhook_refused(self, crawl_api):
        """A non-https callback target would ride the signature and payload
        TLS-less; the door requires https:// (#651)."""
        resp = await crawl_api.client.post(
            "/v1/crawl",
            json=crawl_api.payload(async_mode=True, webhook_url="http://receiver.example/hook"),
        )
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == "validation_error"

    async def test_poll_crawl_completion_surfaces_429_rather_than_treating_it_as_pending(
        self, crawl_api, monkeypatch
    ):
        """A throttled 429 on the status poll must surface explicitly instead of being swallowed as a pending
        poll (the shadow-DOM throttle defect: every non-200 was treated as pending until the 50s deadline)."""

        async def throttled_get(path):
            class Response:
                status_code = 429

            return Response()

        monkeypatch.setattr(crawl_api.client, "get", throttled_get)

        raised: BaseException | None = None
        try:
            await poll_crawl_completion(crawl_api.client, "crawl_throttled", timeout=1.0, interval=0.1)
        # pytest.fail() raises an OutcomeException (BaseException, not Exception), so catch BaseException
        # to observe whatever outcome poll_crawl_completion surfaces for a throttled 429.
        except BaseException as exc:
            raised = exc
        assert raised is not None, "429 was swallowed as pending instead of being surfaced"
        assert "429" in str(raised)
        assert "throttl" in str(raised).lower()


class TestAsyncCrawlJobStoreIntegration:
    """Tests verifying job_store integration for async crawls."""

    async def test_job_store_single_shot_kind(self):
        """Job_store.create_single_shot creates job with SINGLE_SHOT kind."""
        from crawlutron.storage.job_store import JobKind, JobStatus

        with single_shot_job() as (_store, job):
            assert job.job_id == "test-id"
            assert job.kind == JobKind.SINGLE_SHOT
            # Roots are stored in canonical page-identity form: NormalizedUrl admission is the single source
            # of truth for page identity, so the submitted trailing slash is normalized away.
            assert job.root_url == "http://example.com/"
            assert job.status == JobStatus.PENDING
            assert job.frontier == []
            assert job.visited == set()
            assert job.results == []

    async def test_job_store_single_shot_persists_results(self):
        """Results are stored in job.results for SINGLE_SHOT jobs."""
        from crawlutron.storage.job_store import JobKind, JobStatus
        from crawlutron.storage.safe_db import allow_on_loop

        with single_shot_job() as (store, job):
            job.results = [completed_single_shot_payload()]
            with allow_on_loop():
                store.save(job)
                store.set_status("test-id", JobStatus.COMPLETED, expected=JobStatus.PENDING)

            # Load and verify
            loaded = await store.aload("test-id")
            assert loaded is not None
            assert loaded.kind == JobKind.SINGLE_SHOT
            assert loaded.status == JobStatus.COMPLETED
            assert len(loaded.results) == 1
            assert loaded.results[0]["request_id"] == "test-id"


class TestAsyncCrawlShutdownOwnership:
    """The async crawl path is work the job runner already owns a registry for."""

    async def test_an_in_flight_async_crawl_is_cancelled_by_the_shutdown_drain(self, crawl_api, monkeypatch):
        """A Starlette background task is invisible to the runner's registry, so the
        drain documented as stopping the world skips it -- and a crawl past
        shutdown can publish a webhook against dependencies just cleared.
        """
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def blocked_crawl(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        monkeypatch.setattr("crawlutron.service.async_crawl_runner.run_async_crawl", blocked_crawl)

        # A 202 is a promise that the work outlives the request
        body = await asyncio.wait_for(
            accepted_crawl(crawl_api.client, crawl_api.payload(async_mode=True)),
            timeout=5,
        )
        job_id = body["request_id"]
        assert isinstance(job_id, str)

        assert await asyncio.wait_for(started.wait(), timeout=5), "the crawl never started"
        assert job_runner.is_running(job_id), "an in-flight async crawl is invisible to the runner"

        await job_runner.shutdown_job_runner()
        assert await asyncio.wait_for(cancelled.wait(), timeout=5), "shutdown did not stop the crawl"
        assert not job_runner.is_running(job_id)


class TestAsyncCrawlTeardownIsolation:
    """A prior async test's PENDING/RUNNING rows must not bleed into the next quota.
    Anonymous concurrency counts every owned PENDING+RUNNING row, so a leftover row
    from a cancelled test can push a later test over its quota of four."""

    async def test_teardown_clears_a_stray_pending_anonymous_job(self):
        from crawlutron.storage.safe_db import allow_on_loop
        from tests._app_factory import service_app
        from tests._async_harnesses import _drain_running_crawls

        job_store = service_app().state.job_store
        with allow_on_loop():
            job_store.create_single_shot("stray_pending", "http://example.com/", {}, owner="")
        assert (await job_store.aactive_count_for_caller("")) >= 1

        # This is what the crawl_api fixture runs in its teardown.
        await _drain_running_crawls()

        assert (await job_store.aactive_count_for_caller("")) == 0


class TestAsyncCrawlMetrics:
    """The async door's metrics must say what the sync door's say (#314 A6)."""

    async def test_async_crawl_records_elapsed_ms(self, crawl_api):
        """One async crawl updates ``crawler_crawl_seconds_total``: the sync path
        records elapsed through the shared completion helper, so the async path
        does not leave the duration counter frozen at zero."""
        get_metrics().reset()
        before = (await get_metrics().snapshot()).total_elapsed_ms
        await submit_async_crawl(crawl_api.client, crawl_api.payload(async_mode=True))
        after = (await get_metrics().snapshot()).total_elapsed_ms
        assert after > before


class TestAsyncCrawlBatchTruth:
    """A single-shot batch row must record that it is a batch (#314 A7)."""

    async def test_batch_submission_records_frontier_size(self, crawl_api):
        """Three submitted URLs are three frontier rows: the same whole-site
        batch vocabulary, so listing cannot hide the batch behind URL 1."""
        payload = crawl_api.batch_payload(["/", "/page2", "/page3"], async_mode=True)
        body = await accepted_crawl(crawl_api.client, payload)
        request_id = body["request_id"]
        assert isinstance(request_id, str)
        response = await poll_crawl_completion(crawl_api.client, request_id)
        assert response.status_code == 200
        status = (await crawl_api.client.get(f"/v1/jobs/{request_id}")).json()
        assert status["frontier_size"] == 3
        assert status["kind"] == "single_shot"
