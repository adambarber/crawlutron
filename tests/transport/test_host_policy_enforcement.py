from __future__ import annotations

import httpx
import pytest

import crawlutron.transport.fetchers as fetchers_mod
import crawlutron.transport.http_client_pool as pool_mod
from crawlutron.config.settings import CrawlerSettings
from crawlutron.extraction.discovery import extract_post_fetch_discovery
from crawlutron.orchestration.engine import crawl_request
from crawlutron.transport.transport import FetchRequest
from safe_url.normalized_url import NormalizedUrl
from tests._browser_doubles import _fake_browser
from tests._fetch_doubles import FetcherDouble, make_fetch
from tests._policy_factories import canonical, host_policy_for


def _settings(*, allowed: str = "", denied: str = "") -> CrawlerSettings:
    return CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_ALLOWED_HOSTS": allowed,
            "CRAWLUTRON_DENIED_HOSTS": denied,
        }
    )


#: One link deep, ten pages, no robots: the shallowest policy that still exercises discovery, which is the
#: half of these crawls under test.
ONE_HOP_LIMITS = {"max_depth": 1, "max_pages": 10, "respect_robots": False}


def _one_hop_policy(**extra: object) -> dict[str, object]:
    """A one-hop crawl policy, fresh per call because callers may mutate it."""
    return {"limits": dict(ONE_HOP_LIMITS), **extra}


@pytest.mark.parametrize(
    ("allowed", "denied"),
    [
        ("allowed.test", ""),
        ("", "blocked.test"),
        ("allowed.test", "blocked.test"),
    ],
)
async def test_recursive_crawl_never_fetches_policy_blocked_discovered_host(allowed, denied):
    calls: list[str] = []

    fetcher = FetcherDouble(
        lambda url, *_: {
            "status": 200,
            "ctype": "text/html",
            "body": b'<html><body><a href="https://blocked.test/secret">blocked</a></body></html>',
        },
        calls,
    )

    response = await crawl_request(
        {"url": "https://allowed.test/", "policy": _one_hop_policy()},
        settings=_settings(allowed=allowed, denied=denied),
        http_fetcher=fetcher,
    )

    assert response["results"][0].status == "success"
    assert calls == ["https://allowed.test/"]


async def test_sitemap_blocked_host_is_refused_before_page_fetch():
    calls: list[str] = []

    _robots = (
        200,
        b"<urlset><url><loc>https://allowed.test/keep</loc></url>"
        b"<url><loc>https://blocked.test/secret</loc></url></urlset>",
        "application/xml",
    )
    fetcher = FetcherDouble(
        lambda url, _sent_headers, *_: (
            _robots if "/sitemap.xml" in url.raw else (200, b"<html>ok</html>", "text/html")
        ),
        calls,
    )

    response = await crawl_request(
        {"url": "https://allowed.test/", "policy": _one_hop_policy(discovery={"sitemaps": True})},
        settings=_settings(allowed="allowed.test", denied="blocked.test"),
        http_fetcher=fetcher,
    )

    crawled = {result.normalized_url for result in response["results"]}
    assert canonical("https://allowed.test/keep") in crawled
    assert not any(url.startswith("https://blocked.test/") for url in calls)


class _Response:
    def __init__(self, status, headers, url, body=b""):
        self.status_code = status
        self.headers = httpx.Headers(headers)
        self.url = url
        self.body = body

    async def aiter_raw(self):
        if self.body:
            yield self.body


class _Stream:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *args):
        return False


class _Client:
    def __init__(self, response):
        self.response = response
        self.calls: list[tuple[str, bool, dict[str, object] | None]] = []

    def stream(self, method, url, headers=None, timeout=None, follow_redirects=False, extensions=None):
        logical = url.url.raw if isinstance(url, FetchRequest) else url
        if isinstance(url, FetchRequest) and url.tls_hostname:
            extensions = {"sni_hostname": url.tls_hostname}
        self.calls.append((logical, follow_redirects, extensions))
        return _Stream(self.response)


async def test_redirect_to_policy_blocked_host_is_refused_before_fetch(monkeypatch):
    client = _Client(
        _Response(
            302,
            {"location": "https://blocked.test/secret"},
            "https://allowed.test/",
        )
    )
    monkeypatch.setattr(pool_mod, "get_async_http_client", lambda: client)

    policy = host_policy_for("allowed.test", "blocked.test")
    with pytest.raises(ValueError, match="refused admission"):
        await fetchers_mod.default_http_fetcher(
            NormalizedUrl("https://allowed.test/", policy=policy),
            {},
            30,
        )

    assert [url for url, _follow, _ext in client.calls] == ["https://allowed.test/"]
    assert all(follow is False for _url, follow, _ext in client.calls)
    # The logical host is carried to the proxy, so TLS identity rides the extension.
    assert all(ext == {"sni_hostname": "allowed.test"} for _url, _follow, ext in client.calls)


async def test_render_request_never_invokes_worker_for_policy_blocked_host():
    calls: list[str] = []
    rendered = _fake_browser(html="<html></html>", text="rendered")

    async def worker(job):
        calls.append(job.url.raw)
        return rendered(job)

    from crawlutron.models.render_request import RenderRequest
    from crawlutron.service.render import render_request

    with pytest.raises(ValueError, match="host_denied"):
        await render_request(
            RenderRequest.model_validate({"url": "https://blocked.test/secret"}),
            settings=_settings(denied="blocked.test"),
            worker=worker,
        )

    assert calls == []


def _discovery_js_endpoints(html: str, policy) -> list[dict[str, str]]:
    discovered = extract_post_fetch_discovery(
        html,
        canonical("https://allowed.test/page"),
        include_js_endpoints=True,
        host_policy=policy,
    )
    return discovered["js_endpoints"]


def test_js_endpoint_extraction_filters_caller_host_policy():
    """The discovery JS endpoint door applies the caller's host policy, not source policy."""
    policy = host_policy_for("allowed.test", "blocked.test")
    html = "<script>fetch('/api/public'); fetch('https://blocked.test/private');</script>"
    assert _discovery_js_endpoints(html, policy) == [{"url": "https://allowed.test/api/public"}]


def test_js_endpoint_extraction_filters_private_targets_on_real_discovery_path(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")
    policy = host_policy_for("", "")
    html = "<script>fetch('/api/public'); fetch('http://127.0.0.1/private');</script>"
    assert _discovery_js_endpoints(html, policy) == [{"url": "https://allowed.test/api/public"}]


async def test_allow_listed_private_target_is_still_refused(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")
    calls: list[str] = []

    fetcher = FetcherDouble(lambda url, *_: make_fetch(url=url, body=b"<html></html>"), calls)

    with pytest.raises(ValueError, match="private_network_target"):
        await crawl_request(
            {"url": "http://127.0.0.1/private"},
            settings=_settings(allowed="127.0.0.1"),
            http_fetcher=fetcher,
        )

    assert calls == []
