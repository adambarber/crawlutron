"""Transport-level test seams: a scripted httpx transport, and the genuine
curl_cffi fetcher in an isolated spawned interpreter (in-process curl_cffi
busy-spins the GIL). Why and how: ``docs/testing.md`` -> Transport doubles."""

import concurrent.futures
import functools
import multiprocessing
import socket
import sys
import threading
import time
import typing
from collections.abc import Awaitable, Callable, Mapping, Sequence
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from types import FrameType

import httpx
import pytest

from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport.timeouts import stream_read_wait_seconds
from crawlutron.transport.transport import FetchRequest
from crawlutron.vocabulary.limits import DEFAULT_MAX_CONTENT_LENGTH_BYTES
from safe_url.normalized_url import NormalizedUrl
from tests._clocks import HANG_GUARD_SECONDS
from tests._fetch_outcome import FetchFailed, FetchOutcome
from tests._test_frames import innermost_test_frame

_ISOLATED = multiprocessing.get_context("spawn")


def isolated_queue() -> Queue[FetchOutcome]:
    """A queue from the same context as :func:`isolated_process`.

    Its element type is the report both spawned reporters put on it: the one
    declaration of what crosses that boundary."""
    return _ISOLATED.Queue()


def isolated_process(target: Callable[..., None], args: Sequence[object] = ()) -> BaseProcess:
    """A child process that inherits nothing from this test process.

    Named rather than inlined because the start method is the whole point; it
    builds ``BaseProcess``, which the spawn context's factory returns."""
    return _ISOLATED.Process(target=target, args=tuple(args))


class _ScriptedBody(httpx.AsyncByteStream):
    """The bytes a scripted server sent, delivered as a stream.

    ``httpx.Response(content=...)`` reads eagerly and marks the body consumed;
    building from the public ``AsyncByteStream`` says the response is unread."""

    def __init__(self, body: bytes) -> None:
        self._chunks = [body] if body else []

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


class MockResponse(httpx.Response):
    """A real ``httpx.Response`` with a positional-friendly constructor.

    Headers are ``httpx.Headers`` (case-insensitive, two ``Set-Cookie`` lines)
    and the body is a stream, so ``aiter_raw()`` reads it as the fetcher does."""

    def __init__(self, status_code: int, headers: dict[str, str] | None = None, content: bytes = b"") -> None:
        super().__init__(status_code, headers=headers, stream=_ScriptedBody(content))


def _recording_hook[T: httpx.Request | httpx.Response](sink: list[T]) -> Callable[[T], Awaitable[None]]:
    """An httpx event hook that appends every event to `sink`.

    A coroutine function because httpx *awaits* the result; a hook that returns
    ``None`` fails at the client, not at the test that installed it.
    """

    async def hook(event):
        sink.append(event)

    return hook


class ScriptedClient(httpx.AsyncClient):
    """An ``httpx.AsyncClient`` that also keeps the headers it was called with.

    The type owns ``captured_headers`` rather than a factory poking it on
    after construction."""

    def __init__(self, *args, captured_headers: list[httpx.Headers], **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.captured_headers = captured_headers


class _PinnedClient:
    """Adapts a real httpx client to the pooled facade's logical stream verb.

    ``stream`` dials ``request.url.raw``; everything else delegates inward.
    """

    __slots__ = ("_client", "captured_headers")

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        # Only the scripted client carries a captured-headers record; a plain
        # client (e.g. the dispatching transport double) yields an empty list.
        self.captured_headers: list[httpx.Headers] = (
            client.captured_headers if isinstance(client, ScriptedClient) else []
        )

    def stream(self, method: str, request: FetchRequest, **kwargs: typing.Any):
        if "headers" not in kwargs:
            kwargs["headers"] = request.headers
        kwargs.setdefault(
            "extensions",
            {"sni_hostname": request.tls_hostname} if request.tls_hostname else None,
        )
        return self._client.stream(method, request.url.raw, **kwargs)

    def __getattr__(self, name: str) -> object:
        return getattr(self._client, name)


def scripted_transport_client(
    responses: Sequence[httpx.Response],
    *,
    observed_requests: list[httpx.Request] | None = None,
    observed_responses: list[httpx.Response] | None = None,
) -> _PinnedClient:
    """A real ``httpx.AsyncClient`` that answers from `responses`, in call order.

    ``httpx.MockTransport`` is the seam httpx publishes; a call beyond the
    script raises ``IndexError``; the event hooks record request and response.
    """
    captured: list[httpx.Headers] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        captured.append(request.headers)
        return responses[len(captured) - 1]

    client = ScriptedClient(transport=httpx.MockTransport(_handle), captured_headers=captured)
    if observed_requests is not None:
        client.event_hooks["request"].append(_recording_hook(observed_requests))
    if observed_responses is not None:
        client.event_hooks["response"].append(_recording_hook(observed_responses))
    return _PinnedClient(client)


def dispatching_transport_client(handler) -> _PinnedClient:
    """A real ``httpx.AsyncClient`` whose transport asks ``handler`` per request.

    The right shape when the answer depends on where the request went (a
    redirect chain); only the answerer differs from :func:`scripted_transport_client`."""
    return _PinnedClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def allow_scripted_egress(monkeypatch, ip: str = "1.2.3.4") -> None:
    """Stand the SSRF guard down for a target no resolver could answer for.

    A scripted host has no DNS, so the two network-asking seams stand down;
    everything downstream still runs. ``ip`` is public by construction."""
    from crawlutron.transport import pinned_dns as pinned_mod

    monkeypatch.setattr(pinned_mod, "resolve_and_pin_host", lambda url: (url.host, ip))


_RESOLUTION_CHANGED = threading.Condition()
_RESOLUTIONS: dict[object, str] = {}


def _submitting_test_site() -> str:
    """The innermost ``tests`` frame that submitted a resolve, for attribution."""
    frame = innermost_test_frame(__name__)
    return f"{frame[0]}:{frame[1]}" if frame is not None else "?"


def _inside_pinned_dns() -> bool:
    """Whether the submitting stack runs inside the DNS chokepoint."""
    frame: FrameType | None = sys._getframe()
    while frame is not None:
        if frame.f_globals.get("__name__") == "crawlutron.transport.pinned_dns":
            return True
        frame = frame.f_back
    return False


def record_resolution(future) -> None:
    """Track ``future`` under its opener, and drop it on completion."""
    with _RESOLUTION_CHANGED:
        _RESOLUTIONS[future] = _submitting_test_site()
        _RESOLUTION_CHANGED.notify_all()
    future.add_done_callback(resolution_finished)


def resolution_finished(future) -> None:
    """Drop a completed resolution from the tracked set and wake the waiters."""
    with _RESOLUTION_CHANGED:
        _RESOLUTIONS.pop(future, None)
        _RESOLUTION_CHANGED.notify_all()


def wait_resolutions_settled(what: str, timeout: float = 5.0) -> None:
    """Wait for every tracked resolution to finish, naming the openers."""
    with _RESOLUTION_CHANGED:
        if not _RESOLUTION_CHANGED.wait_for(lambda: not _RESOLUTIONS, timeout=timeout):
            raise AssertionError(f"{what}: in flight from {sorted(set(_RESOLUTIONS.values()))}")


_OBSERVER: object | None = None


def dns_resolutions(monkeypatch) -> None:
    """Observe DNS submissions for this test, attributing each to its opener.

    The registry is public read-only state with no change signal, so the
    submission itself is observed: the future's done callback is the discard.
    """
    global _OBSERVER
    current = concurrent.futures.ThreadPoolExecutor.submit
    if current is _OBSERVER:
        return  # already observed in this test: one install, never a wrapper stack
    real_submit = current

    def observed_submit(self, fn, /, *args, **kwargs):
        future = real_submit(self, fn, *args, **kwargs)
        if _inside_pinned_dns():
            record_resolution(future)
        return future

    _OBSERVER = observed_submit
    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", observed_submit)


_SETTLE = threading.Event()


def wait_until(predicate, what: str, timeout: float = 5.0) -> None:
    """Block until ``predicate()`` holds, failing with ``what`` at the bound.

    ``time.sleep`` is a no-op under the suite's fast_sleeps, so a poll written
    with it spins holding the GIL; the Event wait below is a real yield.
    """
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(what)
        _SETTLE.wait(0.001)


class ParkedResolver:
    """Parked DNS workers: the saturation registry is seeded through the real resolve door, so the module
    needs no production test-door symbols. Each ``occupy``d slot parks on an event -- the future registers
    exactly as a real resolve's; ``release`` lets every parked worker return.
    """

    def __init__(self, monkeypatch) -> None:
        self._hold = threading.Event()
        self._entered = 0
        self._entered_lock = threading.Lock()
        self._all_entered = threading.Event()
        self._expected = 0
        dns_resolutions(monkeypatch)

        def parked_getaddrinfo(hostname, *args, **kwargs):
            with self._entered_lock:
                self._entered += 1
                if self._entered >= self._expected:
                    self._all_entered.set()
            self._hold.wait(timeout=10.0)
            raise socket.gaierror("parked resolver released")

        monkeypatch.setattr(socket, "getaddrinfo", parked_getaddrinfo)
        self._callers: list[threading.Thread] = []

    def occupy(self, pinned_dns, count: int) -> None:
        """Park ``count`` resolver workers and wait until all are registered."""

        def call():
            try:
                pinned_dns.bounded_addrinfo("parked.test")
            except Exception as failure:  # the budget expiry after release; nothing to report
                _ = failure

        self._expected = count
        with self._entered_lock:
            self._entered = 0
        self._all_entered.clear()
        for _ in range(count):
            worker = threading.Thread(target=call, daemon=True)
            worker.start()
            self._callers.append(worker)
        # Event-signalled state, never a sleep-poll: every worker reached the
        # resolver, strictly after its caller thread submitted the resolve.
        assert self._all_entered.wait(timeout=5.0), "parked workers never reached the resolver"
        # Registration lands on the caller thread just after submit: yield to the
        # state with a real wait (fast_sleeps turns time.sleep into a no-op).
        wait_until(lambda: pinned_dns.dns_in_flight_resolves() >= count, "parked workers never registered")

    def release(self, pinned_dns) -> None:
        """Let every parked worker return, and wait until the registry drains."""
        self._hold.set()
        for worker in self._callers:
            worker.join(timeout=10.0)
            # A join that times out returns silently, so a worker still running
            # must not be reported as a worker that leaked its registration.
            assert not worker.is_alive(), "a parked worker did not finish inside the hang guard"
        # The joins prove OUR workers landed; the registry is shared, so wait
        # the drain to the exact zero with a real yield, never a GIL-holding poll.
        wait_until(lambda: pinned_dns.dns_in_flight_resolves() == 0, "parked workers never left the registry")


def patch_http_fetcher_transport(
    monkeypatch,
    responses: Sequence[httpx.Response],
    *,
    allow_ssrf_bypass: bool,
) -> _PinnedClient:
    """Point the httpx fetcher at a scripted transport; return the client.

    ``allow_ssrf_bypass`` is required because installing this also installs
    the egress stand-down, and reaching that by accident voids the verdict."""
    if not allow_ssrf_bypass:
        raise ValueError("patch_http_fetcher_transport requires allow_ssrf_bypass=True")

    from crawlutron.transport import http_client_pool as pool_mod

    client = scripted_transport_client(responses)
    monkeypatch.setattr(pool_mod, "get_async_http_client", lambda: client)
    allow_scripted_egress(monkeypatch)
    return client


def _genuine_cffi_outcome(url: str, timeout_seconds: float, max_content_length: int) -> FetchOutcome:
    """Fetch `url` with the real fetcher, right here, and classify the result.

    Returns the production result or a :class:`FetchFailed` naming what ended it;
    see ``tests/_fetch_outcome.py`` for why the boundary needs the second arm.
    """
    import asyncio

    from crawlutron.transport.fetchers import impersonating_fetcher
    from tests._policy_factories import canonical

    async def _fetch():
        return await impersonating_fetcher()(
            canonical(url),
            {},
            timeout_seconds,
            max_content_length,
        )

    try:
        return asyncio.run(_fetch())
    except Exception as failure:
        return FetchFailed(error=type(failure).__name__, detail=str(failure)[:120])


def outcome_worker(
    url: str, timeout_seconds: float, max_content_length: int, out_queue: Queue[FetchOutcome]
) -> None:
    """Subprocess body: hand the parent one outcome and exit.

    Module-level because a spawn target must be importable in the child, and
    separate from the classification the parent asserts on."""
    out_queue.put(_genuine_cffi_outcome(url, timeout_seconds, max_content_length))


def join_or_kill(worker: BaseProcess, join_timeout: float, what: str, measured: str = "") -> None:
    """Wait ``join_timeout`` for ``worker``; kill it and fail if still running.

    A bare ``join(timeout)`` returns and the wedged child keeps running; written
    per test, the terminate step is the part that gets dropped."""
    worker.join(join_timeout)
    if worker.is_alive():
        worker.terminate()
        worker.join()
        pytest.fail(f"{what} was still running {join_timeout:.2f}s after the join{measured}")


def run_isolated_probe(target: Callable[[], None], what: str) -> None:
    """Run a daemon child probe; kill it and fail by name if it outlives the derived guard."""
    bound = isolated_probe_join_timeout()
    assert bound < 120.0, f"probe bound {bound:.2f}s exceeds the 120s pytest timeout"
    worker = isolated_process(target)
    worker.daemon = True
    worker.start()
    try:
        join_or_kill(worker, bound, what, f" (child floor {_measured_child_floor_seconds():.2f}s)")
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
    assert worker.exitcode == 0, f"{what} failed with exit code {worker.exitcode}"


#: Inherited from the flat join_timeout=8.0 this work deleted: the factor scales the
#: measured boot floor (the load-sensitive cost) while the door's wait bound is added whole.
_GUARD_FACTOR = 8.0
_ISOLATED_PROBE_INNER_WAIT_SECONDS = 2.0 * HANG_GUARD_SECONDS  # the child's two declared inner waits
#: The closed port the floor probe dials: connection refused, no fetch work.
_FLOOR_PROBE_URL = "http://127.0.0.1:1/"
#: The measuring child's own bound: fixed and generous, never self-derived.
_FLOOR_PROBE_JOIN_SECONDS = 30.0


@functools.cache
def _measured_child_floor_seconds() -> float:
    """One warm spawned child's floor: interpreter boot plus the worker's imports.

    Measured once per process against a closed port, so the join bound below
    scales with the child cost this machine actually pays, not a flat number."""
    out_queue = isolated_queue()
    worker = isolated_process(
        outcome_worker, (_FLOOR_PROBE_URL, 0.05, DEFAULT_MAX_CONTENT_LENGTH_BYTES, out_queue)
    )
    started = time.monotonic()
    worker.start()
    join_or_kill(worker, _FLOOR_PROBE_JOIN_SECONDS, "the child floor probe")
    return time.monotonic() - started


def isolated_probe_join_timeout() -> float:
    """Spawned-probe join bound: measured floor times the factor plus the child's declared inner waits."""
    return _measured_child_floor_seconds() * _GUARD_FACTOR + _ISOLATED_PROBE_INNER_WAIT_SECONDS


def real_cffi_fetch_outcome(
    url: str,
    *,
    timeout_seconds: float = 10.0,
    max_content_length: int = DEFAULT_MAX_CONTENT_LENGTH_BYTES,
    join_timeout: float | None = None,
) -> FetchOutcome:
    """Run the genuine curl_cffi fetcher against `url` in a spawned interpreter.

    The default join bound derives from the measured child floor plus the timeout,
    so the guard scales with the work it guards; loopback callers set the private env."""
    if join_timeout is None:
        join_timeout = _measured_child_floor_seconds() * _GUARD_FACTOR + stream_read_wait_seconds(
            timeout_seconds
        )
    out_queue = isolated_queue()
    worker = isolated_process(outcome_worker, (url, timeout_seconds, max_content_length, out_queue))
    worker.start()
    join_or_kill(worker, join_timeout, f"the genuine cffi fetcher on {url}")
    if worker.exitcode != 0:
        pytest.fail(f"the cffi worker crashed: exitcode={worker.exitcode} for {url}")
    if out_queue.empty():
        pytest.fail(f"the cffi worker produced no outcome for {url}")
    return out_queue.get()


class ScriptedTransport:
    """A :class:`crawlutron.transport.Transport` double: answers ``fetch()`` from
    a script and records every call (request, max_bytes)."""

    def __init__(
        self,
        script: list[HttpFetchResult | BaseException] | None = None,
    ) -> None:
        self._script = list(script or [])
        self.calls: list[tuple[FetchRequest, int]] = []

    async def fetch(self, request: FetchRequest, *, max_bytes: int) -> HttpFetchResult:
        self.calls.append((request, max_bytes))
        if not self._script:
            raise AssertionError("transport.fetch called beyond the script")
        answer = self._script.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


async def _void_store_cookies(hop_url: NormalizedUrl, response_headers: Mapping[str, str]) -> None:
    """No-op cookie store: the walker's injection seam, for tests that do not pin cookies."""
    return None


__all__ = [
    "FetchOutcome",
    "HttpFetchResult",
    "MockResponse",
    "ScriptedClient",
    "allow_scripted_egress",
    "dispatching_transport_client",
    "isolated_probe_join_timeout",
    "isolated_process",
    "isolated_queue",
    "join_or_kill",
    "outcome_worker",
    "patch_http_fetcher_transport",
    "real_cffi_fetch_outcome",
    "run_isolated_probe",
    "scripted_transport_client",
]
