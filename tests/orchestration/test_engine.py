"""Crawl engine: strategy dispatch, chain edges and scope resolution."""

import asyncio
import urllib.error
import warnings

import pytest

from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.crawl_result import CrawlResult
from crawlutron.models.json_value import JsonValue
from crawlutron.models.result_factory import terminal_attempt
from crawlutron.models.serialization import to_dict
from crawlutron.models.taxonomy import Classification
from crawlutron.transport.scheduler import DomainScheduler
from crawlutron.vocabulary.extraction import EXTRACTION_DOCUMENT, EXTRACTION_FULL
from crawlutron.vocabulary.strategies import BROWSER_HEADLESS, HTTP_DECLARED_CRAWLER
from crawlutron.vocabulary.taxonomy import CrawlClassification
from tests._browser_doubles import _fake_browser
from tests._fetch_doubles import FetcherDouble
from tests._fetcher_factories import (
    crawled_result,
    run_chain,
)
from tests._host_assert import host_in
from tests._policy_factories import (
    canonical,
    http_strategy_policy,
    payload_policy,
)


def http_policy(*strategies: str, extraction: str = "full", **extra) -> CrawlPolicy:
    """The HTTP strategy's policy with a different strategy list or one more key.

    Derived from the shared policy factory rather than re-spelled, so the
    limits and empty header mappings are that factory's to state.
    """
    raw = http_strategy_policy(extraction=extraction).model_dump()
    if strategies:
        raw["strategies"] = list(strategies)
    raw.update(extra)
    return read_policy(raw)


class TestEngineCrawlRequest:
    async def test_crawl_request_http_success(self, base_url):
        result = await crawled_result(
            base_url,
            policy={
                "strategies": [HTTP_DECLARED_CRAWLER],
                "limits": {"timeout_seconds": 10, "max_discovered_links": 50},
                "browser_profile": {"include_markdown": True},
            },
        )
        assert "Example Org" in (result.markdown or "")

    async def test_crawl_request_browser_strategy_without_worker_is_terminal(self, base_url):
        result = await crawled_result(f"{base_url}/", strategies=[BROWSER_HEADLESS], max_discovered_links=10)
        assert result.status == "failed"
        # Terminal: a missing renderer is our own config gap, never a crash to retry.
        assert result.classification == "value_error"
        # `value_error` is generic; the error tag names THIS refusal.
        assert result.error == "browser_worker_unavailable"

    async def test_crawl_request_http_failure_falls_back_to_browser(self, base_url):
        # HTTP fetcher fails -> ladder escalates to browser strategy. A fake
        # browser double drives the dispatch path.
        _robots = (200, "User-agent: *\nAllow: /\n", "text/plain")
        failing_fetcher = FetcherDouble(
            lambda url, _sent_headers, *_: (
                _robots if "/robots.txt" in url.raw else urllib.error.URLError("connection refused")
            )
        )

        result = await crawled_result(
            f"{base_url}/",
            policy={
                "strategies": [HTTP_DECLARED_CRAWLER, BROWSER_HEADLESS],
                "limits": {"timeout_seconds": 20, "max_discovered_links": 50},
                "browser_profile": {"include_markdown": True},
            },
            http_fetcher=failing_fetcher,
            browser_worker=_fake_browser(
                html="<html><body>Example Org</body></html>",
                text="doc",
                status="success",
                classification="rendered",
            ),
        )
        assert result.status == "success"
        assert result.classification == "rendered"
        assert "Example Org" in (result.markdown or "")


def test_seed_freshness_uses_real_default_strategies():
    """Without an explicit strategies list, freshness must probe the
    real default chain -- not the placeholder ["HTTP"], whose cache keys
    can never match anything actually stored."""
    from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
    from crawlutron.orchestration.engine import parse_lastmod, seed_is_fresh
    from crawlutron.transport.content_cache_key import build_content_cache_key
    from crawlutron.transport.request_profile import headers_for_strategy
    from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER

    url = canonical("http://seed-fresh.test/page")
    # Normalized shape but no strategies key: the default must apply.
    policy: dict[str, JsonValue] = {"headers": {}, "request_profile": {}}
    expected_key = build_content_cache_key(
        url,
        HTTP_DECLARED_CRAWLER,
        headers_for_strategy(HTTP_DECLARED_CRAWLER, read_policy(policy), url),
        CrawlExtractionMethod.FULL,
        None,
        None,
    )
    cached_at = parse_lastmod("2024-06-01")

    class _StubCache:
        def cached_at_of(self, key):
            return cached_at if key == expected_key else None

    assert seed_is_fresh(url, "2024-01-01", _StubCache(), read_policy(policy), settings=None) is True


class TestCrawlRequestWebhook:
    async def test_engine_crawl_request_with_webhook(self):
        import asyncio

        from crawlutron.config.settings import CrawlerSettings
        from crawlutron.models.webhook_target import WebhookTarget
        from crawlutron.orchestration.engine import crawl_request
        from safe_url.host_policy import HostPolicy

        async def browser_worker(job):
            return None

        result = await crawl_request(
            {"url": "http://127.0.0.1:1/", "policy": http_policy(extraction="full")},
            settings=CrawlerSettings.from_mapping(),
            browser_worker=browser_worker,
            shutdown_event=asyncio.Event(),
            webhook_url=WebhookTarget.admit("https://webhook.invalid", host_policy=HostPolicy.unrestricted()),
        )
        assert "webhook_url" in result


class TestEngineChainEdges:
    # Uses the module-level _fake_browser worker factory.

    def test_result_dict(self):
        attempt = terminal_attempt(
            strategy=None,
            status="success",
            classification=Classification.rendered,
            elapsed_ms=1,
            error=None,
        )
        d = to_dict(
            CrawlResult(
                url=canonical("http://x/"),
                attempt=attempt,
                final_url=canonical("http://x/"),
                html=None,
                text="t",
                attempts=1,
                domain="x",
                metadata={},
            )
        )
        assert d["url"] == "http://x/"

    def test_payload_policy_rejects_wire_dict(self):
        # The typed funnel takes a validated CrawlRequest only; a model carrying
        # a strategy the vocabulary refuses must not slip past the funnel either.
        from crawlutron.models.crawl_policy import CrawlPolicy

        forged = CrawlPolicy.model_construct()
        # __dict__-level mutation: the funnel, not pydantic, is the subject.
        object.__setattr__(forged, "strategies", ["BOGUS"])
        with pytest.raises(ValueError, match="invalid_policy_strategy"):
            with warnings.catch_warnings():
                # model_construct bypasses field validation by design; the funnel
                # (not pydantic) is the subject, so pydantic's serializer warning is noise.
                warnings.simplefilter("ignore")
                payload_policy(
                    CrawlRequest.model_construct(url="http://x/", policy=forged), PolicyTier.model_defaults()
                )

    async def test_browser_strategy_document_extraction(self, base_url):
        # Live origin: 's robots gate fail-closes connection-refused origins (127.0.0.1:1), so the subject
        # here needs a server that 404s robots.
        result = await crawled_result(
            f"{base_url}/doc",
            policy={
                "strategies": [BROWSER_HEADLESS],
                "extraction": EXTRACTION_DOCUMENT,
                "browser_profile": {"include_markdown": True},
            },
            browser_worker=_fake_browser(html="<html><body>doc table</body></html>"),
        )
        assert result.status == "success"
        assert "doc table" in (result.markdown or "")

    async def test_browser_strategy_full_extraction(self, base_url):
        result = await crawled_result(
            f"{base_url}/doc2",
            policy={
                "strategies": [BROWSER_HEADLESS],
                "extraction": EXTRACTION_FULL,
                "browser_profile": {"include_markdown": True},
            },
            browser_worker=_fake_browser(html="<html><body>full body</body></html>"),
        )
        assert "full body" in (result.markdown or "")

    async def test_browser_strategy_no_content(self, base_url):
        result = await crawled_result(
            f"{base_url}/doc3",
            policy={"strategies": [BROWSER_HEADLESS]},
            browser_worker=_fake_browser(html=None, text=None),
        )
        assert (result.markdown) is None

    async def test_browser_strategy_surfaces_xhr_and_screenshot(self, base_url):
        result = await crawled_result(
            f"{base_url}/doc4",
            policy={"strategies": [BROWSER_HEADLESS]},
            browser_worker=_fake_browser(
                html="<html><body>x</body></html>",
                metadata={
                    "intercepted_xhr": [{"url": "u", "payload": {}}],
                    "screenshot": [{"selector": "s", "screenshot": "BASE64IMG"}],
                },
            ),
        )
        diag = result.diagnostics
        assert "intercepted_xhr" in diag
        assert "screenshot" in diag

    async def test_per_url_budget_fails_slow_chain(self):
        """A URL that blows its total_url_budget_seconds
        must be failed as network_error instead of holding a slot."""

        # True tarpit: never returns until the caller's deadline cancels us.
        async def _never(url, *_):
            await asyncio.Future()

        result = await crawled_result(
            "http://example.com/slow",
            policy={
                "strategies": [HTTP_DECLARED_CRAWLER],
                "limits": {
                    "timeout_seconds": 30,
                    "max_retries": 0,
                    "max_discovered_links": 10,
                    "respect_robots": False,
                    "total_url_budget_seconds": 0.1,
                },
                "headers": {},
                "request_profile": {},
            },
            http_fetcher=FetcherDouble(_never),
        )
        assert result.status == "failed"
        # The budget's classification is precise (url_budget_exceeded), not the generic network_error tail the
        # old hand-built result hard-coded.
        assert result.classification == "url_budget_exceeded"
        assert result.error == "url_budget_exceeded"

    async def test_rate_limited_sets_domain_cooldown(self):
        fetcher = FetcherDouble(
            lambda url, *_: {
                "status": 429,
                "headers": {"retry-after": "30", "content-type": "text/plain"},
                "body": b"rate limited",
            }
        )

        now = [1000.0]
        scheduler = DomainScheduler(
            global_limit=1, per_domain_limit=1, delay_seconds=0.0, clock=lambda: now[0]
        )
        result = await run_chain("http://example.com/", fetcher, policy=http_policy(), scheduler=scheduler)
        assert result.classification == "rate_limited"
        cooldowns = scheduler.domain_cooldowns
        assert host_in(cooldowns, "example.com")
        # The park is the Retry-After duration on the ONE clock, not a wall
        # stamp (#580): still standing at 30-5, gone past 30.
        now[0] += 25.0
        scheduler.purge_expired()
        assert host_in(cooldowns, "example.com")
        now[0] += 10.0
        scheduler.purge_expired()
        assert not host_in(scheduler.domain_cooldowns, "example.com")

    async def test_robots_crawl_delay_sets_domain_min_delay(self, monkeypatch):
        """A host's robots Crawl-delay is honored as a
        per-domain minimum delay during the crawl."""
        calls = []
        orig = DomainScheduler.set_domain_min_delay

        def spy(self, domain, seconds):
            calls.append((domain, seconds))
            return orig(self, domain, seconds)

        monkeypatch.setattr(DomainScheduler, "set_domain_min_delay", spy)

        _robots = (200, "User-agent: *\nCrawl-delay: 2\n", "text/html")
        _home = (200, b"<html><body>ok</body></html>", "text/html")
        await crawled_result(
            "http://example.com/",
            policy=http_policy(),
            http_fetcher=FetcherDouble(
                lambda url, _sent_headers, *_: _robots if "/robots.txt" in url.raw else _home
            ),
        )
        assert any(d == "example.com" and abs(s - 2.0) < 1e-6 for d, s in calls), calls

    def test_effective_max_content_length_scales(self, monkeypatch):
        """Per-page cap shrinks as concurrency rises, floor respected, explicit value wins.

        Concurrency and the RAM budget are pinned so the worker factor is the only
        variable: derived concurrency is itself worker-scaled under the re-reading article."""
        from crawlutron.transport.content_cache_key import effective_max_content_length
        from crawlutron.vocabulary.limits import DEFAULT_MAX_CONTENT_LENGTH_BYTES

        # Explicit value always wins.
        assert effective_max_content_length(CrawlPolicyLimits(max_content_length_bytes=123)) == 123
        # One in-flight request affords the full 10 MiB ceiling.
        assert (
            effective_max_content_length(CrawlPolicyLimits(), global_concurrency=1)
            == DEFAULT_MAX_CONTENT_LENGTH_BYTES
        )
        # Pin both inputs so `conc * worker_count()` is stable across the worker mutation.
        monkeypatch.setenv("CRAWLUTRON_GLOBAL_CONCURRENCY", "400")
        monkeypatch.setenv("CRAWLUTRON_CONTENT_RAM_BUDGET_BYTES", str(1024**3))
        # The default cap is the exact derived value, not a range: RAM budget
        # divided by (pinned concurrency x workers), floored and ceilinged.
        from crawlutron.config.settings_cache import get_cached_settings
        from crawlutron.transport.content_cache_key import content_ram_budget_bytes, worker_count

        conc = max(1, int(get_cached_settings().global_concurrency))
        assert conc == 400, "the pinned operator concurrency did not reach settings"
        expected = min(
            DEFAULT_MAX_CONTENT_LENGTH_BYTES,
            max(
                256 * 1024,
                content_ram_budget_bytes() // (conc * worker_count()),
            ),
        )
        assert effective_max_content_length(CrawlPolicyLimits()) == expected
        # The worker factor is load-bearing: concurrency holds at 400, so 2 workers
        # halve the cap; a mutant deleting * worker_count() cannot survive.
        monkeypatch.setenv("CRAWLUTRON_WORKERS", "2")
        two_workers = effective_max_content_length(CrawlPolicyLimits())
        monkeypatch.setenv("CRAWLUTRON_WORKERS", "1")
        one_worker = effective_max_content_length(CrawlPolicyLimits())
        assert two_workers < one_worker, "deleting * worker_count() survives when workers=1"
        # High concurrency shrinks the cap.
        small = effective_max_content_length(CrawlPolicyLimits(), global_concurrency=400)
        assert small < DEFAULT_MAX_CONTENT_LENGTH_BYTES
        # Floor is respected even at absurd concurrency.
        assert small >= 256 * 1024
        assert effective_max_content_length(CrawlPolicyLimits(), global_concurrency=100000) == 256 * 1024

    async def test_include_html_false_drops_html(self):
        """When include_html is False the raw HTML is not retained in the result."""
        result = await crawled_result(
            "http://example.com/",
            policy=http_policy(browser_profile={"include_html": False, "include_markdown": True}),
            http_fetcher=FetcherDouble(
                lambda url, *_: {
                    "status": 200,
                    "ctype": "text/html",
                    "body": b"<html><body>some page content</body></html>",
                }
            ),
        )
        assert result.html is None
        assert result.markdown


class TestEngineScopeEdges:
    """Cover remaining branches in engine.py"""

    def test_crawl_chain_robots_disallowed(self):
        from crawlutron.transport.results import (
            TerminalResult,
            skipped_engine_result,
        )
        from crawlutron.vocabulary.taxonomy import status_for_classification

        result = skipped_engine_result(
            TerminalResult(
                original_url="http://example.com/page",
                normalized_url=canonical("http://example.com/page"),
                # A disallow precedes any strategy attempt, so the recorded strategy is None, never a label
                # that implies an HTTP fetch happened.
                strategy=None,
                classification=CrawlClassification.robots_disallowed,
                error="robots_txt_disallowed",
            )
        )
        assert result.classification == "robots_disallowed"
        assert result.status == "skipped"
        assert result.attempted_strategies[0].strategy is None
        # The builder and the taxonomy table must agree for this label.
        assert result.status == status_for_classification("robots_disallowed")

    async def test_crawl_chain_continue_on_skip(self):
        # HTTP returns login_required (blocked: two prose signals corroborate), and
        # browser_worker is None -> value_error (terminal, our own config gap).
        result = await run_chain(
            "http://example.com/page",
            FetcherDouble(
                lambda url, *_: {
                    "status": 200,
                    "ctype": "text/html",
                    "body": b"<html><title>Access Denied</title>"
                    b"access denied - please sign in to continue</html>",
                }
            ),
            policy=http_policy(HTTP_DECLARED_CRAWLER, BROWSER_HEADLESS),
        )
        assert result.classification == "value_error"
