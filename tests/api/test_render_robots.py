"""#244/#205: /v1/render must honor options.respect_robots.

A Disallowed target used to render anyway; it is now robots_disallowed before the
browser worker touches it. #620 pins the WHY: refused vs unreachable.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import crawlutron.service.render as render_mod
from tests._fetch_doubles import FetcherDouble
from tests._render_producer import render_stub_request

if TYPE_CHECKING:
    import pytest

    from crawlutron.models.crawl_result import CrawlResult
    from crawlutron.models.result_record import RenderEnvelope


def _robots_body_fetcher(robots_body: str) -> object:
    """A fetcher serving one robots body and the home page."""
    _robots = (200, robots_body, "text/plain")
    _home = (200, b"<html><body>ok</body></html>", "text/html")
    return FetcherDouble(lambda url, _sent_headers, *_: _robots if "/robots.txt" in url.raw else _home)


def _disallow_fetcher() -> object:
    """A fetcher that disallows /secret and serves the home page."""
    return _robots_body_fetcher("User-agent: *\nDisallow: /secret\n")


async def _render(monkeypatch: pytest.MonkeyPatch, *, url: str, respect_robots: bool) -> RenderEnvelope:
    monkeypatch.setattr(render_mod, "default_http_fetcher", _disallow_fetcher())
    return await render_stub_request({"url": url, "options": {"respect_robots": respect_robots}})


def _first_result(envelope: RenderEnvelope) -> CrawlResult:
    """The one result the render stub returns for its single URL."""
    results = envelope["results"]
    assert isinstance(results, list) and results
    return results[0]


def _robots_evaluation(result: CrawlResult) -> object:
    """The ``metadata["robots"]["evaluation"]`` value, narrowed once per assert site."""
    meta = result.metadata
    robots = meta.get("robots")
    assert isinstance(robots, dict)
    return robots.get("evaluation")


def _robots_truncated(result: CrawlResult) -> object:
    """The ``metadata["robots"]["truncated"]`` flag, narrowed once per assert site."""
    meta = result.metadata
    robots = meta.get("robots")
    assert isinstance(robots, dict)
    return robots.get("truncated")


def _status_fetcher(status: int) -> object:
    """A fetcher answering the robots fetch with ``status``, the page with 200."""
    _robots = (status, b"", "text/plain")
    _home = (200, b"<html></html>", "text/html")
    return FetcherDouble(lambda url, _sent_headers, *_: _robots if "/robots.txt" in url.raw else _home)


async def _render_raw(monkeypatch: pytest.MonkeyPatch, *, url: str, fetcher: object) -> RenderEnvelope:
    monkeypatch.setattr(render_mod, "default_http_fetcher", fetcher)
    return await render_stub_request({"url": url, "options": {"respect_robots": True}})


async def test_render_with_respect_robots_disallows_an_explicit_path(monkeypatch):
    result = _first_result(
        await _render(monkeypatch, url="http://render-robots.test/secret", respect_robots=True)
    )
    assert result.classification == "robots_disallowed"
    assert result.status == "skipped"
    assert result.error == "robots_txt_disallowed"


async def test_render_with_respect_robots_allows_an_allowable_path(monkeypatch):
    result = _first_result(await _render(monkeypatch, url="http://render-robots.test/", respect_robots=True))
    assert result.classification == "rendered"  # not robots_disallowed


async def test_render_with_respect_robots_false_is_not_robots_disallowed(monkeypatch):
    result = _first_result(
        await _render(monkeypatch, url="http://render-robots.test/secret", respect_robots=False)
    )
    assert result.classification != "robots_disallowed"


async def test_render_robots_403_refusal_says_refused_not_unreachable(monkeypatch):
    """#620: an explicit 401/403/429 denial carries robots_txt_refused through
    the render door -- a refusal is load-bearing, never read as an outage."""
    result = _first_result(
        await _render_raw(
            monkeypatch, url="http://render-robots-deny.test/secret", fetcher=_status_fetcher(403)
        )
    )
    assert result.classification == "robots_disallowed"
    assert result.error == "robots_txt_refused"
    assert _robots_evaluation(result) == "refused"


async def test_render_robots_loader_failure_fails_closed_as_refused(monkeypatch):
    """#620: an unresolved robots load (loader raises) fails closed as refused --
    never continue past an unresolved denial, and name it refused, not an outage."""
    from crawlutron.transport import robots as robots_transport

    async def raising_loader(*_args, **_kwargs):
        raise OSError("robots fetch exploded")

    monkeypatch.setattr(robots_transport, "load_robots_rules", raising_loader)
    result = _first_result(
        await _render_raw(
            monkeypatch, url="http://render-robots-boom.test/secret", fetcher=_status_fetcher(200)
        )
    )
    assert result.classification == "robots_disallowed"
    assert result.error == "robots_txt_refused"
    assert _robots_evaluation(result) == "refused"


async def test_render_robots_5xx_says_unreachable(monkeypatch):
    """#620: a 5xx robots answer is an outage, not a denial -- unreachable."""
    result = _first_result(
        await _render_raw(
            monkeypatch, url="http://render-robots-5xx.test/secret", fetcher=_status_fetcher(503)
        )
    )
    assert result.classification == "robots_disallowed"
    assert result.error == "robots_txt_unreachable"
    assert _robots_evaluation(result) == "unreachable"
    assert _robots_truncated(result) is False


async def test_a_truncated_disallow_render_denial_surfaces_truncated_true(monkeypatch):
    body = "User-agent: *\nDisallow: /" + "a" * 2100 + "\n"
    result = _first_result(
        await _render_raw(
            monkeypatch,
            url="http://render-trunc-deny.test/secret",
            fetcher=_robots_body_fetcher(body),
        )
    )
    assert result.classification == "robots_disallowed"
    assert _robots_truncated(result) is True


async def test_a_plain_disallow_render_denial_surfaces_truncated_false(monkeypatch):
    result = _first_result(
        await _render_raw(
            monkeypatch,
            url="http://render-plain-deny.test/secret",
            fetcher=_robots_body_fetcher("User-agent: *\nDisallow: /secret\n"),
        )
    )
    assert result.classification == "robots_disallowed"
    assert _robots_truncated(result) is False


async def test_a_chunk_deadline_origin_is_unreachable_and_its_sibling_renders(monkeypatch):
    """A chunk-deadline URL is named unreachable per URL; the sibling still renders.

    Kills the mutant: a policy refusal as the fail-closed value names robots_txt_refused.
    """
    from crawlutron.transport.robots import robots_cache

    robots_cache.clear()

    async def answer(url, _sent_headers, *_args):
        if "/robots.txt" in url.raw:
            if url.host == "render-hang.test":
                await asyncio.Event().wait()
            return (200, "User-agent: *\n", "text/plain")
        return (200, "<html></html>", "text/html")

    monkeypatch.setattr(render_mod, "default_http_fetcher", FetcherDouble(answer))
    envelope = await render_stub_request(
        {
            "urls": ["http://render-hang.test/page", "http://render-ok.test/page"],
            "options": {"respect_robots": True, "timeout_seconds": 1},
        }
    )
    by_url = {row.url.raw: row for row in envelope["results"]}

    hung = by_url["http://render-hang.test/page"]
    assert hung.error == "robots_txt_unreachable"
    assert _robots_evaluation(hung) == "unreachable"
    assert by_url["http://render-ok.test/page"].classification == "rendered"
