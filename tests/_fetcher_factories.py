"""Sanctioned fetch fakes; definitions live in the sibling helper modules.

Fetch doubles are imported here only when the bodies need them; the single
import door for a fetch double is ``tests._fetch_doubles`` (#314, 3.3)."""

from __future__ import annotations

import itertools
import socket
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

import pytest

from crawlutron.admission.policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from tests._browser_doubles import _fake_browser

if TYPE_CHECKING:
    from crawlutron.models.crawl_result import EngineCrawlResult
from tests._clocks import clocked_cache, make_seeded_cache
from tests._crawl_runners import (
    LINKED_PAIR_LIMITS,
    LLM_FORMAT_TEST_HTML,
    RecordingHttpCache,
    _CrawlHttpKwargs,
    _spawn_fetch,
    build_payload,
    crawl_homepage_async,
    crawled_result,
    crawled_results,
    crawled_urls,
    make_crawl_payload,
    run_cached_twice,
    run_chain,
    run_crawl_async,
    run_http_strategy,
    site_linking_to,
    strategy_request,
    xml_page,
)
from tests._fetch_doubles import FetcherDouble
from tests._http_fetch_doubles import (
    FEED_ADVERTISING_PAGE,
    diagnostics_for_failed_probes,
    fake_fetcher,
    run_http_result,
)
from tests._policy_factories import canonical
from tests._transport_doubles import (
    FetchOutcome,
    HttpFetchResult,
    MockResponse,
    ParkedResolver,
    ScriptedClient,
    ScriptedTransport,
    _PinnedClient,
    allow_scripted_egress,
    dispatching_transport_client,
    dns_resolutions,
    isolated_probe_join_timeout,
    isolated_process,
    isolated_queue,
    join_or_kill,
    outcome_worker,
    patch_http_fetcher_transport,
    real_cffi_fetch_outcome,
    record_resolution,
    resolution_finished,
    run_isolated_probe,
    scripted_transport_client,
    wait_resolutions_settled,
    wait_until,
)
from tests._transport_doubles import (
    _void_store_cookies as _void_store_cookies,
)


def _capture_join_bound(monkeypatch, join_target: str, floor_target: str, floor_value: float) -> list[float]:
    """Stub join_or_kill to record each bound; shared so two test files do not
    clone the stub (jscpd zero-clone floor)."""
    recorded: list[float] = []

    def _stub(worker, join_timeout, what, measured=""):
        recorded.append(join_timeout)
        worker.join()

    monkeypatch.setattr(join_target, _stub)
    monkeypatch.setattr(floor_target, lambda floor=floor_value: floor)
    return recorded


def strategy_context(
    *,
    original_url: str,
    normalized_url,
    policy,
    host_policy,
    http_fetcher,
    cache=None,
    content_cache=None,
    caller_validators=None,
    robots_sitemaps=None,
    global_concurrency=None,
    started: float = 0.0,
    ckey: str | None = None,
    max_content_length: int = 0,
    settings=None,
):
    """One honestly typed HTTP strategy context with every optional field defaulted."""
    from crawlutron.transport.http_response import HttpStrategyContext

    return HttpStrategyContext(
        original_url=original_url,
        normalized_url=normalized_url,
        strategy="HTTP_DECLARED_CRAWLER",
        policy=policy,
        host_policy=host_policy,
        http_fetcher=http_fetcher,
        cache=cache,
        content_cache=content_cache,
        caller_validators=caller_validators,
        robots_sitemaps=robots_sitemaps,
        global_concurrency=global_concurrency,
        started=started,
        ckey=ckey,
        max_content_length=max_content_length,
        settings=settings,
    )


def reserved_loopback_socket() -> socket.socket:
    """A live TCP socket bound to port 0; the caller owns it until handoff."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    return sock


def _udp_guard_on(port: int) -> socket.socket:
    """A UDP loopback guard on ``port`` (0 = any), still owned by the caller."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", port))
    return sock


def _tcp_side_is_free(port: int) -> bool:
    """Can a TCP rival bind ``port``? Only then is the dial refused, not answered."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        probe.close()
    return True


def reserved_refusal_socket(candidates: Iterable[int] = ()) -> socket.socket:
    """A UDP loopback guard on a TCP-free port: the dial is refused, never answered.

    Fast-refusal door: TCP is checked then released (a rival can still bind in the
    window); candidates are tried first and a taken port is never returned.
    """
    for port in itertools.chain(candidates, itertools.repeat(0, 100)):
        try:
            sock = _udp_guard_on(port)
        except OSError:
            continue
        if _tcp_side_is_free(int(sock.getsockname()[1])):
            return sock
        sock.close()
    raise OSError("no TCP-free loopback port for a refusal guard")


def owned_refusal_socket(candidates: Iterable[int] = ()) -> socket.socket:
    """A TCP loopback guard bound (never listening) and held for the whole dial.

    Owning the port closes the check-to-dial window a rival listener slips
    through; a non-listening port drops the dial on macOS and RSTs it on Linux.
    """
    for port in itertools.chain(candidates, itertools.repeat(0, 100)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            sock.close()
            continue
        return sock
    raise OSError("no loopback TCP port for an owned refusal guard")


async def invoke_http_strategy(
    monkeypatch: pytest.MonkeyPatch,
    *,
    policy: CrawlPolicy | dict[str, JsonValue],
    resp: Callable[[object], HttpFetchResult],
    global_concurrency: int | None = None,
    cap_capture: list[int] | None = None,
) -> EngineCrawlResult:
    def answer(url, _sent_headers, *_):
        return resp(url)

    fetcher_double = FetcherDouble(answer, record_cap=cap_capture, answer_is_response=True)
    kwargs: _CrawlHttpKwargs = {}
    if global_concurrency is not None:
        kwargs["global_concurrency"] = global_concurrency
    return await run_http_strategy(
        url="http://example.com/",
        policy=policy,
        http_fetcher=fetcher_double,
        **kwargs,
    )


async def invoke_browser_strategy(
    monkeypatch: pytest.MonkeyPatch,
    *,
    policy: CrawlPolicy | dict[str, JsonValue],
    html: str,
    text: str = "Hello world",
) -> EngineCrawlResult:
    from crawlutron.transport.browser_result import browser_strategy_result

    return await browser_strategy_result(
        request=strategy_request("http://example.com/", policy, "BROWSER_HEADLESS"),
        browser_worker=_fake_browser(html=html, text=text),
    )


async def run_default_http_fetcher(url: str, headers=None, *, pin=None):
    """The real default fetcher. ``pin`` is accepted for call-site compatibility
    but ignored: the proxy owns target DNS and the only dial.
    """
    from crawlutron.transport.fetchers import default_http_fetcher

    _ = pin
    return await default_http_fetcher(
        canonical(url),
        {} if headers is None else headers,
        30,
    )


def make_expiring_cache(tmpdir, *, max_total_bytes: int = 10_000):
    """Two entries that expire at the same instant, and the clock to expire them.

    A test about TTL and byte accounting needs a budget it can overrun and two
    entries it can age out, which is the pair of values the loop below seeds.
    """
    return make_seeded_cache(
        tmpdir,
        "a",
        "b",
        value="x" * 100,
        default_ttl=10,
        max_entries=100,
        max_total_bytes=max_total_bytes,
    )


__all__ = [
    "FEED_ADVERTISING_PAGE",
    "FetchOutcome",
    "HttpFetchResult",
    "LINKED_PAIR_LIMITS",
    "LLM_FORMAT_TEST_HTML",
    "MockResponse",
    "ParkedResolver",
    "RecordingHttpCache",
    "ScriptedClient",
    "ScriptedTransport",
    "_PinnedClient",
    "_capture_join_bound",
    "_spawn_fetch",
    "allow_scripted_egress",
    "build_payload",
    "clocked_cache",
    "crawl_homepage_async",
    "crawled_result",
    "crawled_results",
    "crawled_urls",
    "diagnostics_for_failed_probes",
    "dispatching_transport_client",
    "dns_resolutions",
    "fake_fetcher",
    "invoke_browser_strategy",
    "invoke_http_strategy",
    "isolated_probe_join_timeout",
    "isolated_process",
    "isolated_queue",
    "join_or_kill",
    "make_crawl_payload",
    "make_expiring_cache",
    "make_seeded_cache",
    "outcome_worker",
    "patch_http_fetcher_transport",
    "real_cffi_fetch_outcome",
    "record_resolution",
    "resolution_finished",
    "run_cached_twice",
    "run_chain",
    "run_crawl_async",
    "run_default_http_fetcher",
    "run_http_result",
    "run_http_strategy",
    "run_isolated_probe",
    "scripted_transport_client",
    "site_linking_to",
    "wait_resolutions_settled",
    "wait_until",
    "xml_page",
]
