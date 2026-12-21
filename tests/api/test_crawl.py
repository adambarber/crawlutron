"""End-to-end /v1/crawl behavior against a real local HTTP server (no mocks)."""

import asyncio
import json

import pytest
from lxml import html as lxml_html

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from crawlutron.storage.job_store import TERMINAL_STATUSES
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from crawlutron.vocabulary.taxonomy import status_for_classification
from tests._assertions import (
    accepted_crawl,
    assert_result_failed,
    browser_integration_test,
    completed_crawl,
    poll_until,
    poll_webhook_delivery,
    submit_async_crawl,
    wire_dict,
    wire_member,
    wire_result,
    wire_results,
    wire_verdict,
)
from tests._fetcher_factories import make_crawl_payload
from tests._host_assert import host_of
from tests._policy_factories import crawl_policy
from tests.api._asgi_base import _AsgiEndpointTests

#: Discovery turned fully on. Three tests assert on what robots, sitemaps and feeds contributed, and spelling
#: the triple at each is how one of them kept asking for feeds the fixture never served.
DISCOVERY_ALL: JsonValue = {"robots": True, "sitemaps": True, "feeds": True}

#: A scope the loopback fixture cannot match -- the point of the scope tests is that the discovered links are
#: *outside* it.
EXAMPLE_SCOPE = "https://example.com/"

#: Room for 100 links and one level of depth, so the scope is the only thing deciding what comes back.
WIDE_LIMITS: JsonValue = {"max_discovered_links": 100, "max_depth": 1}

#: The statuses a job settles in, read off the store's own set rather than re-spelled.
SETTLED_STATUSES = frozenset(status.value for status in TERMINAL_STATUSES)


async def _terminal_status(client, job_id: str) -> str | None:
    """Poll one job's status over HTTP until it settles, then return that status.

    The poll yields on the CONDITION (``poll_until``'s own guard bounds it), so no
    test here guesses at a wall-clock deadline for how long a crawl takes.
    """
    status: str | None = None

    async def _settled() -> bool:
        nonlocal status
        response = await client.get(f"/v1/jobs/{job_id}")
        assert response.status_code == 200, response.text
        status = response.json()["status"]
        return status in SETTLED_STATUSES

    await poll_until(_settled, timeout=60.0, message=f"job {job_id} never reached a terminal state")
    return status


class TestCrawlApi(_AsgiEndpointTests):
    """Tests using pytest fixtures and ASGI transport."""

    async def test_v1_crawl_returns_unified_response_with_markdown_and_diagnostics(self):
        body = await completed_crawl(
            self.client,
            make_crawl_payload(
                f"{self.base}/",
                policy={
                    "strategies": [HTTP_DECLARED_CRAWLER],
                    "browser_profile": {"include_markdown": True},
                },
            ),
        )
        assert "request_id" in body
        assert body["submitted_count"] == 1
        assert "policy_schema_version" in body
        assert body["success"] is True
        result = wire_result(body)
        assert "Example Org" in str(result["markdown"])
        diagnostics = wire_member(result, "diagnostics")
        assert "content_metrics" in diagnostics
        metadata = wire_member(result, "metadata")
        assert metadata.get("json_ld") is not None
        # Plain single-page crawl skips link extraction entirely
        assert result["discovered_link_count"] == 0
        assert result["discovered_links"] == []
        # Next_page_url stays a standard field regardless
        assert result["next_page_url"] == f"{self.base}/page2"

    async def test_default_crawl_carries_no_markdown_and_the_openapi_text_agrees(self):
        """The advertised default must match an observed response, not just the policy object."""
        body = await completed_crawl(self.client, make_crawl_payload(f"{self.base}/"))
        result = wire_result(body)
        assert result["markdown"] is None
        assert result["text"] is not None
        openapi = await self.client.get("/openapi.json")
        description = openapi.json()["paths"]["/v1/crawl"]["post"]["description"]
        assert "Returns LLM-friendly condensed Markdown" not in description

    async def test_v1_crawl_batch_returns_one_result_per_url(self):
        payload = make_crawl_payload(
            f"{self.base}/",
            urls=[f"{self.base}/", f"{self.base}/page2"],
            policy={
                "strategies": [HTTP_DECLARED_CRAWLER],
                "browser_profile": {"include_markdown": True},
            },
        )
        payload.pop("url")
        body = await completed_crawl(self.client, payload)
        assert body["submitted_count"] == 2
        results = wire_results(body)
        assert len(results) == 2
        assert "Example Org" in str(wire_dict(results[0], "results[0]")["markdown"])

    async def test_v1_crawl_discovery_includes_robots_and_sitemap(self):
        payload = make_crawl_payload(
            f"{self.base}/",
            policy=crawl_policy([HTTP_DECLARED_CRAWLER], discovery=DISCOVERY_ALL),
        )
        result = wire_result(await completed_crawl(self.client, payload))
        diagnostics = wire_member(result, "diagnostics")
        robots = wire_member(diagnostics, "robots")
        assert robots["allowed"] is True
        sitemaps = robots["sitemaps"]
        assert isinstance(sitemaps, list)
        assert f"{self.base}/sitemap.xml" in sitemaps
        discovery = wire_member(diagnostics, "discovery")
        sitemap_urls = discovery["sitemap_urls"]
        assert isinstance(sitemap_urls, list)
        assert f"{self.base}/page1" in sitemap_urls
        assert f"{self.base}/page2" in sitemap_urls

    async def test_v1_crawl_404_is_classified_not_found(self):
        result = wire_result(await completed_crawl(self.client, make_crawl_payload(f"{self.base}/missing")))
        assert_result_failed(result, "not_found")

    async def test_v1_crawl_rejects_payload_without_url(self):
        resp = await self.client.post("/v1/crawl", json={"policy": {"strategies": [HTTP_DECLARED_CRAWLER]}})
        assert resp.status_code == 422

    async def test_v1_crawl_scope_records_out_of_scope_links(self):
        # The scope restricts frontier expansion only.
        payload = make_crawl_payload(
            f"{self.base}/",
            policy=crawl_policy([HTTP_DECLARED_CRAWLER], scope=EXAMPLE_SCOPE, limits=WIDE_LIMITS),
        )
        result = wire_result(await completed_crawl(self.client, payload))
        count = result["discovered_link_count"]
        assert isinstance(count, int) and count >= 1
        links = result["discovered_links"]
        assert isinstance(links, list)
        for link in links:
            normalized = link["normalized_url"] if isinstance(link, dict) else link
            assert host_of(normalized) != "example.com", (
                f"discovered link {normalized!r} matches the scope; fixture is on loopback"
            )

    async def test_v1_crawl_webhook_returns_202_and_delivers(self, monkeypatch):
        from tests._api_harnesses import issue_agent_key
        from tests._app_factory import service_app
        from tests._webhook_doubles import recorded_webhook_posts

        recorded = recorded_webhook_posts(monkeypatch)
        _secret, _owner, headers = await issue_agent_key(service_app().state.caller_key_store)
        body = await accepted_crawl(
            self.client,
            {
                "url": f"{self.base}/",
                "policy": {
                    "strategies": [HTTP_DECLARED_CRAWLER],
                    "limits": {"timeout_seconds": 10, "max_retries": 0, "max_discovered_links": 50},
                },
                "webhook_url": "https://webhook.example.com/sink",
            },
            headers=headers,
        )
        assert "status_url" in body
        # The accepted envelope is a promise that the work outlives the request, so the delivery is polled for
        # rather than assumed to have already happened by the time the 202 came back.
        delivered = await poll_webhook_delivery(recorded)
        assert delivered["submitted_count"] == 1
        assert "results" in delivered

    async def test_metrics_endpoint_exposes_prometheus_text(self):
        await self.client.post("/v1/crawl", json=make_crawl_payload(f"{self.base}/"))
        resp = await self.client.get("/metrics")
        assert resp.status_code == 200, resp.text
        assert "crawler_crawl_requests_total" in resp.text
        assert "crawler_crawl_results_total" in resp.text

    async def test_v1_crawl_jsonl_output_format(self):
        # Output_format=jsonl returns newline-delimited JSON (one object per URL).
        resp = await self.client.post(
            "/v1/crawl", json=make_crawl_payload(f"{self.base}/", output_format="jsonl")
        )
        assert resp.status_code == 200, resp.text
        assert "application/x-ndjson" in resp.headers.get("content-type", "")
        lines = [ln for ln in resp.text.splitlines() if ln.strip()]
        assert len(lines) == 1
        obj = json.loads(lines[0])
        assert obj["original_url"] == f"{self.base}/"
        assert obj["status"] == "success"
        assert obj["classification"] == "rendered"

    async def test_v1_crawl_markdown_output_format(self):
        resp = await self.client.post(
            "/v1/crawl",
            json=make_crawl_payload(
                f"{self.base}/",
                output_format="markdown",
                policy={
                    "strategies": [HTTP_DECLARED_CRAWLER],
                    "browser_profile": {"include_markdown": True},
                },
            ),
        )
        assert resp.status_code == 200, resp.text
        assert "text/markdown" in resp.headers.get("content-type", "")
        assert f"# {self.base}" in resp.text
        assert "Example Org" in resp.text

    async def test_v1_crawl_csv_output_format(self):
        resp = await self.client.post(
            "/v1/crawl", json=make_crawl_payload(f"{self.base}/", output_format="csv")
        )
        assert resp.status_code == 200, resp.text
        assert "text/csv" in resp.headers.get("content-type", "")
        rows = [ln for ln in resp.text.splitlines() if ln.strip()]
        assert rows[0].startswith("original_url,")
        assert len(rows) == 2  # header + one result

    async def test_v1_crawl_unsupported_output_format_rejected(self):
        resp = await self.client.post(
            "/v1/crawl", json=make_crawl_payload(f"{self.base}/", output_format="xml")
        )
        assert resp.status_code == 422

    async def test_serialize_or_reject_value_error_covered(self, monkeypatch):
        """Monkeypatch serialize_results to raise in crawl_endpoint's namespace;
        exercises _serialize_or_reject's ValueError handler (crawl_endpoint.py:104-105).
        """

        def _raise(*args, **kwargs):
            raise ValueError("unsupported_output_format: test")

        monkeypatch.setattr("crawlutron_rest.api.crawl_endpoint.serialize_results", _raise)

        resp = await self.client.post(
            "/v1/crawl", json=make_crawl_payload(f"{self.base}/", output_format="json")
        )
        assert resp.status_code == 422, resp.text


class TestMapApi(_AsgiEndpointTests):
    """/v1/map against a real local server (no mocks)."""

    def _map_payload(self, **extra):
        payload = {
            "url": f"{self.base}/",
            "policy": {
                "strategies": ["HTTP_DECLARED_CRAWLER"],
                "limits": {"timeout_seconds": 10, "max_retries": 0, "max_discovered_links": 50},
            },
        }
        payload.update(extra)
        return payload

    async def test_v1_map_returns_url_frontier(self):
        resp = await self.client.post("/v1/map", json=self._map_payload())
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "all_urls" in body
        # Sitemap advertises /page1 and /page2, resolved to absolute URLs against the origin (SiteMapResponse
        # contract).
        assert f"{self.base}/page2" in body["all_urls"]
        # Robots points at /sitemap.xml
        assert f"{self.base}/sitemap.xml" in body["sitemaps"]
        # In-page links are discovered too
        assert len(body["links"]) >= 1

    async def test_v1_map_rejects_missing_url(self):
        resp = await self.client.post("/v1/map", json={"policy": {"strategies": ["HTTP_DECLARED_CRAWLER"]}})
        assert resp.status_code == 422


class TestShadowDomApi(_AsgiEndpointTests):
    """Shadow-DOM flattening via browser renderer (real camoufox)."""

    @pytest.mark.real_sleeps
    @browser_integration_test
    async def test_v1_crawl_shadow_dom_flattened(self):
        # One real browser per test invocation, created and torn down on the
        # test's own loop so no Camoufox process leaks into later tests.
        from crawlutron.config.settings_cache import get_cached_settings
        from crawlutron.transport.browser_pool import close_browser_pool, initialize_browser_pool

        # The production shape: the app hands the pool its settings, which install
        # the loopback SSRF proxy; a bare pool now refuses at launch (#1814).
        await initialize_browser_pool(get_cached_settings())
        try:
            # #1154: headed Firefox empties the 35s sync door; async door polls completion instead.
            # Poll deadline = 45s declared timeout_seconds + 5s margin = 50s; under the 120s ceiling.
            _, completed = await submit_async_crawl(
                self.client,
                {
                    "url": f"{self.base}/shadow",
                    "async_mode": True,
                    "policy": {
                        "strategies": ["BROWSER_HEADLESS"],
                        "limits": {"timeout_seconds": 45, "max_retries": 0, "max_discovered_links": 50},
                    },
                },
                timeout=50.0,
                interval=2.0,  # ANON_MAX_REQUESTS=120 per 60s; 2.0s -> 25 polls/50s under quota
            )
            result = wire_verdict(completed.json())
            assert result["status"] == "success", result
            # The verdict, not a blind index: a launch that died names its
            # classification here instead of leaving an empty list to explode.
            assert status_for_classification(str(result["classification"])) == "success", result
            # The fixture also carries both strings inside a <script>, so only the
            # parsed structure can tell flattening from no flattening.
            tree = lxml_html.fromstring(str(result.get("html") or ""))
            anchors = tree.xpath('//*[@id="host"]//a[@href="/shadow-link"]')
            assert anchors, "the shadow anchor was not flattened into its host's light DOM"
            assert anchors[0].text_content() == "Shadow Link"
        finally:
            await close_browser_pool()


class TestJobApi(_AsgiEndpointTests):
    """Job API integration tests (real server)."""

    async def _seed_job(self, root_url):
        """Seed a persisted row directly; create_endpoint refuses."""
        from crawlutron.storage.safe_db import allow_on_loop
        from tests._app_factory import service_app

        with allow_on_loop():
            job = service_app().state.job_store.create(root_url, CrawlPolicy())
        self._seeded_ids.append(job.job_id)
        return job.job_id

    async def test_sync_crawl_timeout_refuses_504_instead_of_empty_200(self, monkeypatch):
        """A sync crawl exceeding the policy timeout is a typed 504 envelope, never an
        empty 200 {submitted_count: 0, results: []}; the bound is policy-derived."""
        from crawlutron_rest.api import crawl_endpoint
        from tests._clocks import stalled_loop_clock

        # Policy timeout 20 + floor 5 = 25s; settings default 30 + floor 5 = 35s and the
        # request-body idle window (30s) would not arm the 26s clock ceiling.
        stalled_loop_clock(monkeypatch, jump=50.0, arm_below=26.0)

        async def _hanging_crawl(
            payload_dict,
            *,
            settings,
            shutdown_event,
            url_pairs=None,
            spill_store=None,
            policy_file_sha256=None,
        ):
            _ = payload_dict, settings, shutdown_event, url_pairs, spill_store, policy_file_sha256
            await asyncio.Event().wait()

        monkeypatch.setattr(crawl_endpoint, "execute_crawl", _hanging_crawl)
        payload = make_crawl_payload(
            f"{self.base}/",
            policy={"strategies": [HTTP_DECLARED_CRAWLER], "limits": {"timeout_seconds": 20}},
        )
        resp = await self.client.post("/v1/crawl", json=payload)
        assert resp.status_code == 504, resp.text
        body = resp.json()
        assert body == {
            "code": "effect_timeout",
            "message": "sync crawl effect timed out after 20.0s",
            "details": {},
        }
        assert not (
            resp.status_code == 200 and body.get("submitted_count") == 0 and body.get("results") == []
        ), "timeout must not return the old empty-200 envelope"

    @pytest.fixture(autouse=True)
    def _purge_seeded_rows(self):
        """Tombstone every row this class seeded, so a PENDING anonymous seed
        cannot bleed into a later test's caller quota (the anonymous shared
        bucket counts PENDING+RUNNING rows; #209-family leak)."""
        self._seeded_ids: list[str] = []
        yield
        from crawlutron.storage.safe_db import allow_on_loop
        from tests._app_factory import service_app

        job_store = service_app().state.job_store
        with allow_on_loop():
            for job_id in self._seeded_ids:
                job_store.delete(job_id)

    async def test_v1_jobs_create_runs_and_list_get(self):
        # Create starts a background runner; with the fixture server the job completes a real whole-site crawl
        # through the shared engine.
        resp = await self.client.post(
            "/v1/jobs",
            json={
                "root_url": f"{self.base}/",
                "policy": {
                    "strategies": ["HTTP_DECLARED_CRAWLER"],
                    "limits": {"timeout_seconds": 10, "max_retries": 0},
                },
            },
        )
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]

        # The runner reaches a terminal state; the wait yields on the CONDITION, so
        # it never bets on how long the crawl takes.
        status = await _terminal_status(self.client, job_id)
        assert status == "completed", status

        # State inspection of directly-persisted rows still works
        seeded = await self._seed_job(f"{self.base}/")
        # Anonymous listing is refused wholesale (#1028): list as a keyed caller.
        from tests._app_factory import service_app

        keys = service_app().state.caller_key_store
        issued = await keys.aissue_key("list-probe")
        resp2 = await self.client.get("/v1/jobs", headers={"x-api-key": issued.secret})
        assert resp2.status_code == 200
        # Anonymous per-record lookup still works for the anonymous caller's own job.
        resp3 = await self.client.get(f"/v1/jobs/{seeded}")
        assert resp3.status_code == 200
        job = resp3.json()
        assert job["job_id"] == seeded
        assert job["status"] == "pending"
        assert job["frontier_size"] == 1

    async def _assert_unknown_action_refused_without_side_effect(
        self, job_id: str, expected_status: str
    ) -> None:
        """An unknown control action is refused; ``expected_status`` is the state
        *before* the bad request, so asserting the row is unchanged is what makes
        this a refusal test (a fixed ``pending`` would pass under a silent advance).
        """
        resp_bad = await self.client.post(f"/v1/jobs/{job_id}/control", json={"action": "invalid"})
        assert resp_bad.status_code == 422
        # The Literal at the model refuses the action before the handler runs, so the
        # code is the wire validator's, not the router's former "invalid_action".
        assert resp_bad.json()["code"] == "validation_error"
        resp_after = await self.client.get(f"/v1/jobs/{job_id}")
        assert resp_after.json()["status"] == expected_status

    async def test_v1_jobs_control_transitions_persisted_row(self):
        # Directly-persisted (never-run) rows are PENDING: pause implies an active run (409). Cancel is valid
        # from pending (aborts before start).
        job_id = await self._seed_job(f"{self.base}/")
        resp_pause = await self.client.post(f"/v1/jobs/{job_id}/control", json={"action": "pause"})
        assert resp_pause.status_code == 409, resp_pause.text
        assert resp_pause.json()["code"] == "invalid_state"

        resp_cancel = await self.client.post(f"/v1/jobs/{job_id}/control", json={"action": "cancel"})
        assert resp_cancel.status_code == 200, resp_cancel.text
        assert resp_cancel.json()["status"] == "cancelled"

        # Unknown actions stay 422 (shape validation precedes dispatch), and the cancelled row is still
        # cancelled -- the rejection is side-effect free.
        await self._assert_unknown_action_refused_without_side_effect(job_id, "cancelled")

    async def test_v1_jobs_delete_of_persisted_row(self):
        job_id = await self._seed_job(f"{self.base}/")

        resp_del = await self.client.delete(f"/v1/jobs/{job_id}")
        assert resp_del.status_code == 200
        assert resp_del.json() == {"deleted": True, "job_id": job_id}

        # Verify deleted
        resp_get = await self.client.get(f"/v1/jobs/{job_id}")
        assert resp_get.status_code == 404

    async def test_v1_jobs_invalid_action(self):
        job_id = await self._seed_job(f"{self.base}/")

        await self._assert_unknown_action_refused_without_side_effect(job_id, "pending")
