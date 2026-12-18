"""Pooled client lifecycle shared by the HTTP facade: build once per loop, supersede cleanly."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from http.cookiejar import CookieJar as _StdlibCookieJar
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, cast

import httpx

from crawlutron.config.pool_sizing import http_pool_limits
from crawlutron.runtime import process_state
from crawlutron.runtime.resource_lifecycle import DeferredClose, record_declined_close
from crawlutron.transport.egress_proxy_runtime import (
    egress_proxy_url,
    has_egress_proxy,
)
from crawlutron.transport.pooled_client_release import (
    PENDING_CLIENT_CLOSE,
    PENDING_CLIENT_CLOSE_LOCK,
    PooledClient,
    bound_loop_of,
    close_on_fresh_loop,
    close_on_thread,
    discard_if_unowned_loop,
    drain_pending_client_closes,
    safe_aclose,
)
from crawlutron.transport.timeouts import Timeouts
from crawlutron.transport.transport import FetchRequest
from crawlutron.vocabulary.identity import DEFAULT_USER_AGENT
from crawlutron.vocabulary.limits import HTTP_KEEPALIVE_EXPIRY_SECONDS
from safe_url.host_policy import HostPolicy

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings


PooledClientBuilder = Callable[["CrawlerSettings | None"], PooledClient]

__all__ = [
    "LoopBoundPooledClient",
    "PENDING_CLIENT_CLOSE_MAX",
    "PooledClientBuilder",
    "T",
    "bind_to_running_loop",
    "close_async_http_client",
    "get_async_http_client",
    "http_singleton",
    "swap_pooled_builders",
]

_DEFAULT_HTTP_CLIENT: httpx.AsyncClient | None = None

# Dirty flag: a pooled client was built since the flag was last reset; the
# harness's per-test reset reads it via the public ``clients_were_built`` door.
_CLIENTS_BUILT: bool = False


_HTTP_CLIENT_INIT_LOCK = threading.Lock()


def _build_async_client(settings: CrawlerSettings | None = None) -> PooledClient:
    """Build the pooled client: settings pick the proxy and host policy, the
    connection pool is derived from one memory measurement, never from settings."""
    if settings is None:
        settings = _default_settings()
    max_connections, max_keepalive = http_pool_limits()
    client = httpx.AsyncClient(
        http2=True,
        proxy=egress_proxy_url(HostPolicy.from_settings(settings), settings=settings),
        trust_env=False,
        # Providers are operator-configured endpoints, so a redirect is suspicious
        # and never followed here; the crawl fetcher performs its own hops.
        follow_redirects=False,
        timeout=Timeouts.defaults().as_httpx(),
        limits=httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_keepalive,
            keepalive_expiry=HTTP_KEEPALIVE_EXPIRY_SECONDS,
        ),
        headers={"User-Agent": DEFAULT_USER_AGENT},
        # An inert jar, so cookies only ever flow through the namespaced
        # _GLOBAL_COOKIE_JAR chokepoint.
        cookies=_NoStoreCookieJar(),
    )
    return bind_to_running_loop(_PooledHttpClient(client))


# Superseded loop-bound pooled clients awaiting a loop to close on -- one bounded
# backlog and reaper cover both httpx and curl_cffi kinds.

PENDING_CLIENT_CLOSE_MAX = 32


def _queue_superseded_close(old_client: PooledClient) -> PooledClient | None:
    """Track one superseded pooled client; return whatever the cap displaced.
    The dedupe check lives inside the cap branch so a re-entrant append+pop
    race cannot pop two distinct entries. The caller releases the displaced object *outside* the lock.
    """
    stale_to_release: PooledClient | None = None
    with PENDING_CLIENT_CLOSE_LOCK:
        already_queued = old_client in PENDING_CLIENT_CLOSE
        if not already_queued:
            if len(PENDING_CLIENT_CLOSE) >= PENDING_CLIENT_CLOSE_MAX:
                stale_to_release = PENDING_CLIENT_CLOSE.pop(0)
            PENDING_CLIENT_CLOSE.append(old_client)
    return stale_to_release


def _release_dropped_client(
    stale_to_release: PooledClient | None,
    *,
    is_closed: Callable[[PooledClient], bool] | None = None,
) -> None:
    """Best-effort release of a client the cap displaced, run outside the close lock.
    Sync close() is called directly when present; otherwise the coroutine
    teardown is scheduled through the shared owner, or the reference dropped if none runs.
    """
    if stale_to_release is None:
        return
    close = getattr(stale_to_release, "close", None)
    if close is not None and not asyncio.iscoroutinefunction(close):
        with contextlib.suppress(Exception):
            close()
        return
    _schedule_client_close(
        stale_to_release,
        is_closed=_client_is_closed if is_closed is None else is_closed,
    )


def _client_is_closed(client: PooledClient) -> bool:
    """Whether a pooled client reports itself closed, when it can say so -- a
    defensive fallback for callers with no descriptor. An absent is_closed means
    "cannot say", which is NOT closed; this returns False and lets the caller's predicate decide.
    """
    return bool(getattr(client, "is_closed", False))


def _schedule_client_close(client: PooledClient | None, *, is_closed: Callable[[PooledClient], bool]) -> None:
    """Best-effort async close of a superseded pooled client through the shared
    owner; the caller keeps the predicate, the owner keeps the mechanism."""
    if client is None or is_closed(client):
        return
    _SUPERSEDED_CLOSE.schedule(client, skip_if_closed=False)


class LoopBoundPooledClient:
    """One pooled client per running loop, released on loop change.
    :meth:`current` reads the module global; :meth:`_supersede` and :meth:`_rebuild`
    implement the three-step lifecycle, and ``is_closed`` is the kind's own close predicate.
    """

    __slots__ = ("build", "consults_settings", "is_closed", "lock", "slot", "namespace")

    def __init__(
        self,
        *,
        slot: str,
        build: PooledClientBuilder,
        is_closed: Callable[[PooledClient], bool],
        lock: threading.Lock,
        consults_settings: bool,
        namespace: dict[str, PooledClient | None] | None = None,
    ) -> None:
        self.slot = slot
        self.build = build
        self.is_closed = is_closed
        self.lock = lock
        self.consults_settings = consults_settings
        # The pooled instance lives in the module global named by ``slot``; the
        # facade owns that global, so the singleton passes its own globals in.
        self.namespace = globals() if namespace is None else namespace

    # -- pooled instance: the module global named by ``slot`` ----------------

    @property
    def current(self) -> PooledClient | None:
        """The pooled client as the module global holds it (late-bound)."""
        return cast(PooledClient | None, self.namespace[self.slot])

    def _set_current(self, value: PooledClient | None) -> None:
        self.namespace[self.slot] = value

    def _supersede(self, superseded: PooledClient) -> None:
        """Track and best-effort-close a client that is being replaced."""
        _release_dropped_client(_queue_superseded_close(superseded), is_closed=self.is_closed)
        # The descriptor decides reuse-safety for its own kind: a shared probe with
        # "missing means closed" would never close curl_cffi sessions.
        if not self.is_closed(superseded):
            _schedule_client_close(superseded, is_closed=self.is_closed)

    def _rebuild(self, settings: CrawlerSettings | None, superseded: PooledClient | None) -> PooledClient:
        """Build the replacement, then release the old client. Lock held; a failed build
        propagates. Both kinds are declared deps, so there is no "unavailable" state
        to recover from, and the superseded client is still released on the failing path.
        """
        if settings is None and self.consults_settings:
            # Deferred env walk: paid only when a client is actually built, so
            # operator pool limits are read fresh at every rebuild.
            settings = _default_settings()
        try:
            built = self.build(settings)
        except Exception:
            self._set_current(None)
            if superseded is not None:
                self._supersede(superseded)
            raise
        self._set_current(built)
        self._mark_built()
        if superseded is not None:
            self._supersede(superseded)
        return built

    def clients_were_built(self) -> bool:
        """Whether a pooled client was built since the flag was last reset."""
        return _CLIENTS_BUILT

    def reset_clients_built_flag(self) -> None:
        """Clear the dirty flag so the next test starts clean."""
        global _CLIENTS_BUILT
        _CLIENTS_BUILT = False

    def _mark_built(self) -> None:
        global _CLIENTS_BUILT
        _CLIENTS_BUILT = True

    def get(self, settings: CrawlerSettings | None = None) -> PooledClient:
        """Return the pooled client bound to the current event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self.lock:
            current = self.current
            if current is None or self.is_closed(current):
                # Nothing to release: never built, or already closed by someone
                # else. A closed client owns no live sockets.
                return self._rebuild(settings, None)
            if bound_loop_of(current) is loop:
                # Hot path: a pooled client alive on the current loop is reused as
                # is; settings are pool config consumed only at construction.
                return current
            return self._rebuild(settings, current)

    async def shutdown(self) -> None:
        """Release the pooled client and the queued superseded clients.

        Each reference is cleared only after its close returns: a cancellation
        lands inside the await, and the slot must still name what it did not close.
        """
        while True:
            with PENDING_CLIENT_CLOSE_LOCK:
                if not PENDING_CLIENT_CLOSE:
                    break
                client = PENDING_CLIENT_CLOSE.pop(0)
            try:
                await safe_aclose(client)
            except BaseException:
                with PENDING_CLIENT_CLOSE_LOCK:
                    PENDING_CLIENT_CLOSE.insert(0, client)
                raise
        current = self.current
        if current is not None:
            await safe_aclose(current)
            if self.current is current:
                self._set_current(None)


class _PooledHttpClient:
    """Facade over the pooled httpx client exposing logical dial verbs only.

    Every verb dials a FetchRequest; raw URL dials are inexpressible.
    """

    __slots__ = ("_bound_loop", "_client")

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._bound_loop: asyncio.AbstractEventLoop | None = None

    @property
    def is_closed(self) -> bool:
        """Whether the underlying pooled client reports itself closed."""
        return bool(getattr(self._client, "is_closed", False))

    async def aclose(self) -> None:
        """Close the underlying pooled client; httpx has no sync ``close``."""
        await self._client.aclose()

    async def close(self) -> None:
        """Close: httpx closes through ``aclose``, which this delegates to.

        Deliberately async so the release path never closes the transport off-loop.
        """
        await self.aclose()

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        request: FetchRequest,
        *,
        timeout: httpx.Timeout | None = None,
        headers: dict[str, str] | None = None,
        content: bytes | None = None,
        json: object | None = None,
        data: dict[str, str] | None = None,
        follow_redirects: bool | None = None,
    ) -> AsyncGenerator[httpx.Response, None]:
        """One logical stream via the proxy: TLS attests the logical host."""
        extensions = {"sni_hostname": request.tls_hostname} if request.tls_hostname else None
        kwargs: dict[str, Any] = {
            "headers": headers if headers is not None else request.headers,
            "content": content,
            "json": json,
            "data": data,
            "extensions": extensions,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        if follow_redirects is not None:
            kwargs["follow_redirects"] = follow_redirects
        async with self._client.stream(method, request.url.raw, **kwargs) as response:
            if request.is_proxy_dial_failure(response.headers):
                raise httpx.ConnectError("egress proxy could not reach the pinned target")
            yield response

    def get(self, request: FetchRequest) -> AbstractAsyncContextManager[httpx.Response]:
        """Logical GET: the proxy resolves and dials the request URL."""
        return self.stream("GET", request)

    def post(self, request: FetchRequest) -> AbstractAsyncContextManager[httpx.Response]:
        """Logical POST: the proxy resolves and dials the request URL."""
        return self.stream("POST", request)


# The two pooled clients, described once and managed by the code above.
_HTTP_CLIENT_SINGLETON = LoopBoundPooledClient(
    slot="_DEFAULT_HTTP_CLIENT",
    build=cast(PooledClientBuilder, _build_async_client),
    is_closed=lambda client: bool(getattr(client, "is_closed", False)),
    lock=_HTTP_CLIENT_INIT_LOCK,
    consults_settings=True,
)


def get_async_http_client(settings: CrawlerSettings | None = None) -> _PooledHttpClient:
    """Return the pooled client facade bound to the current event loop.
    The client is reused while the running loop is unchanged (HTTP/2 connection
    pooling) and rebuilt if the loop changes (e.g. test harness ``asyncio.run`` sequences).
    """
    pooled = _HTTP_CLIENT_SINGLETON.get(settings)
    # The builder always returns the facade wrapping an httpx client, so the cast
    # names the real returned type.
    return cast(_PooledHttpClient, pooled)


async def close_async_http_client() -> None:
    """Close the shared async client on service shutdown."""
    await _HTTP_CLIENT_SINGLETON.shutdown()


class _NoStoreCookieJar(_StdlibCookieJar):
    """A cookie jar that never stores or replays anything, so a long-lived pooled
    client cannot leak cookies across tenants (the cffi session's discard_cookies
    closes the same leak). Basing on the ALIASED stdlib jar keeps it inert.
    """

    def extract_cookies(self, response, request=None):
        return None


def _default_settings() -> CrawlerSettings:
    """Get default crawler settings for HTTP client configuration."""
    from crawlutron.config.settings_cache import get_cached_settings

    return get_cached_settings()


class _LoopBound(Protocol):
    """A pooled client carrying the event loop it was built on, an attribute the
    module installs (neither httpx nor curl_cffi declares it); the type lives
    here once, as a Protocol, rather than a suppression at each site that writes it.
    """

    _bound_loop: asyncio.AbstractEventLoop | None


def bind_to_running_loop[T](client: T) -> T:
    """Stamp a freshly built pooled client with the loop it was built on -- the
    single reader-safe writer of ``_bound_loop``. None is an answer, not a failure:
    a client built outside a loop has none, so the next ``get`` rebuilds rather than hand out an unusable one.
    """
    bound = cast(_LoopBound, client)
    try:
        bound._bound_loop = asyncio.get_running_loop()
    except RuntimeError:
        bound._bound_loop = None
    return client


def _record_superseded_close_evicted(client: PooledClient) -> None:
    """Record a superseded client close displaced by the bounded owner."""
    record_declined_close("superseded_close_evicted", type(client).__name__)


def _record_superseded_close_abandoned(client: PooledClient) -> None:
    """Record a superseded client close released unsettled past the ceiling."""
    record_declined_close("superseded_close_abandoned", type(client).__name__)


_SUPERSEDED_CLOSE: DeferredClose[PooledClient] = DeferredClose(
    aclose=safe_aclose,
    max_pending=PENDING_CLIENT_CLOSE_MAX,
    on_evict=_record_superseded_close_evicted,
    on_abandon=_record_superseded_close_abandoned,
)

T = TypeVar("T")


def _reset() -> None:
    """Release every process-wide object this module holds.
    The two lazily-created clients and the pending-close queue are one unit: a
    queue holding a released client outlives its loop, so resetting one without the rest leaves a wrong state.
    """
    from crawlutron.transport.pooled_client_release import (
        clear_pending_client_closes,
    )
    from crawlutron.transport.pooled_socket_abort import abort_transport_sockets

    if _DEFAULT_HTTP_CLIENT is not None:
        bound = bound_loop_of(_DEFAULT_HTTP_CLIENT)
        if bound is not None and bound.is_closed():
            # The owning loop is dead: no loop can complete its transports'
            # close, so abort the sockets directly (the unraisable __del__ family).
            abort_transport_sockets((bound,))
        discard_if_unowned_loop(close_async_http_client, "_DEFAULT_HTTP_CLIENT", globals(), reset=True)
    # Failed rebuild can leave current=None with a queued superseded client;
    # close it instead of dropping it (socket-leak family).
    if PENDING_CLIENT_CLOSE:
        try:
            running = asyncio.get_running_loop() is not None
        except RuntimeError:
            running = False
        if running:
            close_on_thread(drain_pending_client_closes)
        else:
            close_on_fresh_loop(drain_pending_client_closes)
    clear_pending_client_closes()
    _SUPERSEDED_CLOSE.cancel_and_settle()


def http_singleton() -> LoopBoundPooledClient:
    """The pooled httpx descriptor, for builder substitution at the shared seam."""
    return _HTTP_CLIENT_SINGLETON


def _has() -> bool:
    """Whether a client, queued close, superseded close, or proxy is still held."""
    held = _DEFAULT_HTTP_CLIENT is not None or bool(PENDING_CLIENT_CLOSE) or has_egress_proxy()
    return held or _SUPERSEDED_CLOSE.pending_count > 0


process_state.register(__name__, _reset, _has)


@contextmanager
def swap_pooled_builders(
    swaps: list[tuple[LoopBoundPooledClient, PooledClientBuilder]],
) -> Generator[None]:
    """Rebind the given pooled singletons' builders, restored on the way out.

    The builders are the one part of the pools a caller can legitimately supply;
    the builder and the client installed at entry both return when the block exits.
    """
    saved = [(singleton, singleton.build, singleton.current) for singleton, _ in swaps]
    for singleton, builder in swaps:
        singleton.build = builder
    try:
        yield
    finally:
        for singleton, original, installed in saved:
            singleton.build = original
            if singleton.current is not installed:
                substituted = singleton.current
                # A client the block closed mid-flight is a cleared slot; reinstalling it
                # would hand every later caller a dead pooled client.
                if installed is None or not singleton.is_closed(installed):
                    singleton._set_current(installed)
                    if substituted is not None:
                        singleton._supersede(substituted)
