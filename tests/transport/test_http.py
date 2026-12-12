"""HTTP fetch strategy behavior against a real local server (no mocks)."""

from crawlutron.admission.policy import read_policy
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.json_value import JsonValue
from crawlutron.models.taxonomy import Classification
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.fetch_policy import looks_like_binary_body
from crawlutron.transport.fetchers import default_http_fetcher
from crawlutron.transport.http import http_strategy_result
from crawlutron.transport.results import crawl_result_from_engine_result
from crawlutron.vocabulary.extraction import EXTRACTION_FULL
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from safe_url.normalized_url import NormalizedUrl
from tests._assertions import assert_result_success
from tests._fetch_doubles import FetcherDouble
from tests._fetcher_factories import (
    run_http_strategy,
    strategy_request,
)
from tests._policy_factories import canonical
from tests.helpers.server import BLOCKED_HTML


def http_policy(**overrides: JsonValue) -> CrawlPolicy:
    raw: dict[str, JsonValue] = {
        "strategies": [HTTP_DECLARED_CRAWLER],
        "extraction": EXTRACTION_FULL,
        "scope": None,
        "limits": {
            "timeout_seconds": 10,
            "max_retries": 0,
            "challenge_wait_seconds": 15,
            "max_discovered_links": 50,
        },
        "headers": {},
        "request_profile": {"user_agent_family": "generic_crawler", "cookie_jar": "none"},
        "browser_profile": {},
        "discovery": {},
    }
    raw.update(overrides)
    return read_policy(raw)


async def _run(
    *,
    url,
    strategy=HTTP_DECLARED_CRAWLER,
    policy: CrawlPolicy | dict[str, JsonValue] | None = None,
    http_fetcher=default_http_fetcher,
    **kwargs,
):
    """Drive the real ``http_strategy_result`` for one page.

    Page identity is one argument (no misspelling five params); the strategy,
    policy and fetcher default to the single "declared strategy" combination.
    """
    return await http_strategy_result(
        request=strategy_request(url, http_policy() if policy is None else policy, strategy),
        http_fetcher=http_fetcher,
        **kwargs,
    )


async def _run_homepage_with_markdown(base_url: str):
    """Homepage crawl with markdown opted in, asserted successful."""
    result = await _run(
        url=f"{base_url}/",
        policy=http_policy(browser_profile={"include_markdown": True}),
    )
    assert_result_success(result)
    return result


def _html_fetcher(html: str):
    """An async fetcher that serves a fixed HTML body for any URL."""
    return FetcherDouble(lambda url, *_: {"status": 200, "ctype": "text/html", "body": html.encode("utf-8")})


def _run_kwargs(fetcher, url: str = "http://x.test/"):
    """The default ``_run`` keyword set for ``fetcher``, driving one page."""
    return dict(
        url=url,
        http_fetcher=fetcher,
        cache=HttpCache(),
        content_cache=None,
    )


class TestHttpStrategy:
    async def test_fetch_boundary_lowercases_response_headers(self, tmp_path):
        """The fetch boundary lowercases response headers (pins `finish_fetch`
        and `FetchedResponse.of`); unit test pins expires_seconds."""
        from crawlutron.transport.content_cache import ContentCache

        # Serve a response with mixed-case headers including ETag (required for cache store)
        def respond(url, sent_headers):
            return {
                "status": 200,
                "body": b"<html>ok</html>",
                "ctype": "text/html",
                "headers": {"ETag": "'test-etag'", "Content-Type": "text/html"},
            }

        fetcher = FetcherDouble(lambda url, sent_headers, *_: respond(url, sent_headers))
        # Custom cache that captures headers before lowercasing them

        class _CaptureCache(HttpCache):
            captured_headers: dict[str, str] | None = None

            def store(self, key, headers):
                self.captured_headers = dict(headers)
                super().store(key, headers)

        cache = _CaptureCache()
        # A content cache gives the validator store an identity to key on; without
        # one the store is deliberately skipped (nothing could ever read it).
        result = await _run(
            url="http://x.test/", http_fetcher=fetcher, cache=cache, content_cache=ContentCache(tmp_path)
        )

        assert result.status == "success"
        assert cache.captured_headers is not None
        # All header keys must already be lowercased by the fetch boundary
        for key in cache.captured_headers:
            assert key == key.lower(), f"Header key '{key}' not lowercased by fetch boundary"

    async def test_discovery_fetch_omits_page_conditional_headers(self):
        # If-None-Match / If-Modified-Since belong to the HTML page request. Forwarding them to
        # robots.txt/sitemap fetches invites false 304s -- discovery fetches get base headers only.
        recorded: list[tuple[NormalizedUrl, dict[str, str]]] = []

        def respond(url, headers):
            recorded.append((url, headers))
            return (200, b"<html><body><a href='/p'>p</a></body></html>", "text/html")

        fetcher = FetcherDouble(lambda url, sent_headers, *_: respond(url, sent_headers))

        cache = HttpCache()
        cache.store(canonical("http://x.test/").raw, {"etag": '"page-etag-v1"'})
        await _run(
            policy=http_policy(discovery={"robots": True}),
            url="http://x.test/",
            http_fetcher=fetcher,
            cache=cache,
            content_cache=None,
        )
        robot_calls = [h for u, h in recorded if u.raw.endswith("/robots.txt")]
        assert robot_calls, "discovery never fetched robots.txt"
        for headers in robot_calls:
            lower = {k.lower() for k in headers}
            assert "if-none-match" not in lower
            assert "if-modified-since" not in lower

    async def test_html_diagnostics_skipped_without_discovery(self):
        # html_diagnostics (frames/forms via lxml parse) must be skipped when discovery is not requested, to
        # avoid a redundant HTML parse on every page of a content-only crawl.
        html = "<html><body><iframe src='/x'></iframe></body></html>"

        fetcher = _html_fetcher(html)
        kwargs = _run_kwargs(fetcher)
        # Discovery omitted -> no frames in diagnostics
        r1 = await _run(policy=http_policy(discovery=None), **kwargs)
        assert "frames" not in r1.diagnostics
        # Discovery requested -> frames computed
        r2 = await _run(policy=http_policy(discovery={"sitemaps": True}), **kwargs)
        assert "frames" in r2.diagnostics

    async def test_http_strategy_extracts_html_markdown_content_only(self, base_url):
        result = await _run_homepage_with_markdown(base_url)
        assert "Example Org" in (result.text or "")
        assert "Example Org" in (result.markdown or "")
        assert result.discovered_link_count == 0
        assert result.discovered_links == ()
        assert result.next_page_url == canonical(f"{base_url}/page2")
        assert result.http_status == 200

    async def test_http_strategy_default_drops_markdown_keeps_text_and_html(self):
        """No ``include_markdown``: the record carries no markdown while text and
        html are still delivered."""
        html = "<html><body>Example Org page</body></html>"
        result = await _run(url="http://example.com/", http_fetcher=_html_fetcher(html))
        assert result.markdown is None
        assert result.html is not None
        assert result.text is not None

    async def test_http_strategy_include_markdown_true_carries_markdown(self):
        """``include_markdown=true``: real markdown is retained on the record."""
        html = "<html><body><h1>Example Org</h1><p>Body text here</p></body></html>"
        result = await _run(
            url="http://example.com/",
            policy=http_policy(browser_profile={"include_markdown": True}),
            http_fetcher=_html_fetcher(html),
        )
        assert result.markdown is not None
        assert "# Example Org" in result.markdown

    async def test_http_strategy_404_classified_not_found(self, base_url):
        result = await _run(
            url=f"{base_url}/missing",
        )
        assert result.status == "failed"
        assert result.classification == "not_found"
        assert result.http_status == 404

    async def test_http_strategy_access_denied_page_blocked(self):
        """A prose "access denied" page classifies as access_denied, and the evidence
        names the signature that decided it -- a status default would classify the same
        page without the classifier reading a word.
        """
        result = await _run(**_run_kwargs(_html_fetcher(BLOCKED_HTML), url="http://blocked.test/"))
        assert result.classification == "access_denied"
        assert result.status == "blocked"
        # The evidence names the prose signature that decided it: a status-code default
        # would classify the same page without the classifier having read a word.
        assert [(row["classification"], row["signature"]) for row in result.classification_evidence] == [
            (Classification.access_denied, "access denied")
        ]

    async def test_http_stored_validator_without_a_body_is_not_replayed(self, base_url):
        """A seeded validator store with no cached body must not yield a bodyless 304."""
        url = f"{base_url}/with_etag"
        cache = HttpCache()
        cache.store(canonical(url).raw, {"etag": "v1"})
        result = await _run(
            url=url,
            cache=cache,
        )
        assert result.http_status == 200
        assert result.classification == "rendered"
        assert result.text

    async def test_http_csv_document_via_http(self, base_url):
        result = await _run(
            url=f"{base_url}/sample.csv",
            policy=http_policy(browser_profile={"include_markdown": True}),
        )
        assert "Alice" in (result.markdown or "")
        assert "|" in (result.markdown or "")

    async def test_http_json_document_via_http(self, base_url):
        result = await _run(
            url=f"{base_url}/sample.json",
            policy=http_policy(browser_profile={"include_markdown": True}),
        )
        assert "a: 1" in (result.markdown or "")

    async def test_http_pdf_table_preserved_via_http(self, base_url):
        result = await _run(
            url=f"{base_url}/sample_table.pdf",
            policy=http_policy(browser_profile={"include_markdown": True}),
        )
        assert "Name" in (result.markdown or "")
        assert "Department" in (result.markdown or "")
        assert "Salary" in (result.markdown or "")
        assert "| Alice | Engineering | 120000 |" in (result.markdown or "")

    def test_looks_like_binary_body_detects_archives(self):
        assert looks_like_binary_body(b"PK\x03\x04", "application/octet-stream", canonical("http://x/a.zip"))
        assert not looks_like_binary_body(b"<html>", "text/html", canonical("http://x/"))
        assert not looks_like_binary_body(b"%PDF-1.4", "application/pdf", canonical("http://x/a.pdf"))

    async def test_crawl_request_async_returns_unified_results_dict(self, base_url):
        result = await _run_homepage_with_markdown(base_url)
        assert "Example Org" in result.markdown

    async def test_js_endpoints_and_sitemap_discovery_gated_without_discovery(self):
        # The heavier discovery-only extras -- JS-endpoint extraction and the remote sitemap/feed discovery
        # fetches -- must be skipped when discovery is not requested, to avoid per-page regex scans and extra
        html = (
            "<html><body>"
            "<a href='/page2'>next</a>"
            "<script>fetch('https://api.example.com/data')</script>"
            "</body></html>"
        )

        fetcher = _html_fetcher(html)
        kwargs = _run_kwargs(fetcher)
        # Discovery omitted -> js_endpoints empty, no discovery diagnostics block
        r1 = await _run(policy=http_policy(discovery=None), **kwargs)
        assert r1.diagnostics["js_endpoints"] == []
        assert "discovery" not in r1.diagnostics
        # Content-only crawl: link extraction skipped entirely
        assert r1.discovered_link_count == 0
        # Discovery requested -> js_endpoints extracted; the (remote) sitemap/feed discovery is performed, so
        # the robots diagnostics block is populated (proving the gated function ran for this crawl).
        r2 = await _run(
            policy=http_policy(discovery={"robots": True, "sitemaps": True, "feeds": True}), **kwargs
        )
        assert isinstance(r2.diagnostics["js_endpoints"], list)
        assert r2.diagnostics["js_endpoints"]  # non-empty: HTML contains a fetch() endpoint
        assert "robots" in r2.diagnostics


async def test_recursive_crawl_drops_sitewide_lists_from_page_diagnostics(monkeypatch):
    # During recursive crawls, site-wide sitemap/feed URL lists are frontier seeds, not per-page payload --
    # returning them on every page's diagnostics wastes memory across thousands of pages.
    import crawlutron.transport.fetch_policy as http_mod

    async def fake_diag(**kwargs):
        return {
            "discovery": {"sitemap_urls": ["https://x.test/sitemap.xml"], "feeds": ["https://x.test/feed"]}
        }

    monkeypatch.setattr(http_mod, "discovery_diagnostics", fake_diag)

    fetcher = FetcherDouble(
        lambda url, *_: {"status": 200, "ctype": "text/html", "body": b"<html><body>x</body></html>"}
    )

    kwargs = _run_kwargs(fetcher)
    r_rec = await _run(
        policy=http_policy(
            discovery={"sitemaps": True}, limits={"timeout_seconds": 10, "max_retries": 0, "max_depth": 1}
        ),
        **kwargs,
    )
    r_flat = await _run(policy=http_policy(discovery={"sitemaps": True}), **kwargs)

    rec_disc = r_rec.diagnostics.get("discovery") or {}
    assert "sitemap_urls" not in rec_disc and "feeds" not in rec_disc
    flat_disc = r_flat.diagnostics.get("discovery") or {}
    assert flat_disc.get("sitemap_urls") == ["https://x.test/sitemap.xml"]
    assert flat_disc.get("feeds") == ["https://x.test/feed"]


class TestHttpStrategyRetry:
    async def test_http_strategy_with_cffi_retry(self):
        from crawlutron.transport.cache import HttpCache

        # The cffi retry is the second step, so the sequence is the fixture: attempt one fails, attempt two
        # succeeds.
        _steps = [
            ConnectionError("first attempt fails"),
            (200, b"<html><body>recovered</body></html>", "text/html"),
        ]
        _n = {"value": 0}

        def _sequenced_answer(url, *_):
            index = _n["value"]
            _n["value"] += 1
            if index >= len(_steps):
                raise AssertionError(f"unscripted fetch #{index + 1}: {url}")
            return _steps[index]

        retry_fetcher = FetcherDouble(_sequenced_answer)

        result = await run_http_strategy(
            url="http://x/",
            policy={
                "strategies": ["HTTP_DECLARED_CRAWLER"],
                "extraction": "full",
                "headers": {},
                "limits": {"timeout_seconds": 5, "max_retries": 1, "max_discovered_links": 10},
            },
            http_fetcher=retry_fetcher,
            cache=HttpCache(),
        )
        assert result.classification == "rendered"


async def test_a_binary_body_result_keeps_its_attempt_type_for_the_render_adapter():
    """A binary response must reach the render pipeline as an EngineCrawlResult.

    The binary copy is rebuilt via ``asdict``, recursing the attempt list into
    plain dicts -- correct-looking, failing only when the adapter reads a field.
    """
    # An archive: inside the detector's real contract (PK magic under a non-text content type).
    archive = b"PK\x03\x04" + b"\x00" * 64

    binary_fetcher = FetcherDouble(
        lambda url, *_: {"status": 200, "ctype": "application/octet-stream", "body": archive}
    )

    result = await _run(**_run_kwargs(binary_fetcher))

    # The binary no-text terminal result: not an error, and not a render.
    assert result.classification == "binary_no_text"
    assert result.attempted_strategies
    # The declared type, not a dict that merely happens to have the right keys.
    assert all(isinstance(a, CrawlStrategyAttempt) for a in result.attempted_strategies)
    assert result.attempted_strategies[0].elapsed_ms > 0

    # And the adapter that reads those attributes must not raise.
    adapted = crawl_result_from_engine_result(result, url=canonical("http://x.test/"))
    assert adapted.classification == "binary_no_text"
    assert adapted.elapsed_ms == result.attempted_strategies[0].elapsed_ms
    assert adapted.attempts == len(result.attempted_strategies)
