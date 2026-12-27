"""The watches API over a test's own store: the real router with store and
settings overridden, lived in its own module because both the endpoint suite and
the store-offload guard need the same app.
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.watch_state import WatchState
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service import watch_sweep
from crawlutron.service.watch_sweep import WatchSweeper
from crawlutron.storage.result_store import CrawlSpillStore
from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_rest.api.dependencies import get_settings, get_watch_store
from crawlutron_rest.api.watch_router import router as watch_router
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from tests._app_harnesses import harness_app
from tests._policy_factories import UNRESTRICTED_HOST_POLICY

# The sandbox has no reliable external DNS, so admit the sample webhook target
# through a stub: the delivery URL passes through unchanged and SSRF/host policy
# admission is exercised by the webhook-door tests, not by the sweep mechanics.
class _StubTarget:
    def __init__(self, raw: str, host_policy):
        self._raw = raw
        self.target = _StubPolicy(host_policy)

    def delivery_url(self) -> str:
        return self._raw

    def redacted(self) -> str:
        return self._raw


class _StubPolicy:
    def __init__(self, host_policy):
        self.policy = host_policy


WebhookTarget.admit = classmethod(  # type: ignore[assignment]
    lambda cls, raw, *, host_policy: _StubTarget(raw, host_policy)
)

WATCH_INTERVAL = 3600
WATCH_WEBHOOK = "https://watcher.example.com/hook"
# The default registration target; passing target=None means a poll-only watch.
DEFAULT_TARGET = WebhookTarget.admit(WATCH_WEBHOOK, host_policy=UNRESTRICTED_HOST_POLICY)


def loopback_url(server) -> str:
    """The loopback URL of a served fixture."""
    return f"http://127.0.0.1:{server.server_port}/"


def sweeper_under(watch_store, host_policy: HostPolicy, spill_store=None) -> WatchSweeper:
    """Sweeper over this test's store under ``host_policy``: the live policy a
    stored webhook is re-admitted against, which is what the sweep's refusals read."""
    if spill_store is None:
        spill_store = CrawlSpillStore(":memory:")
    return WatchSweeper(
        watch_store,
        host_policy=host_policy,
        settings=CrawlerSettings.from_mapping(),
        spill_store=spill_store,
    )


def default_sweeper(watch_store, spill_store=None) -> WatchSweeper:
    """Sweeper over this test's store under the unrestricted host policy."""
    return sweeper_under(watch_store, UNRESTRICTED_HOST_POLICY, spill_store)


def register_watch(
    watch_store,
    url: NormalizedUrl,
    *,
    at: float = 0.0,
    target: WebhookTarget | None = DEFAULT_TARGET,
    owner: str = "",
) -> WatchState:
    """One watch row at the suite's standard interval, through the real store."""
    return watch_store.create(url, webhook_url=target, interval_seconds=WATCH_INTERVAL, now=at, owner=owner)


def stub_transient_failure(monkeypatch) -> None:
    """Stub execute_crawl to a transport-level failure: the transient shape the
    watch must ride out (no admission verdict at all, so nothing deactivates)."""

    async def _fail(payload, *, settings, shutdown_event, urls=None, spill_store=None):
        raise ConnectionError("the origin is down")

    monkeypatch.setattr(watch_sweep, "execute_crawl", _fail)


def capture_announcements(monkeypatch):
    """The deliveries the drain POSTed, in order; the outbound HTTP seam is
    stubbed to a capturing transport double, and the caller drives the public
    drain (``drain_watch_deliveries``) to deliver each ready row."""
    from crawlutron.storage import watch_deliveries

    calls: list[tuple[str, object]] = []

    async def _capture(url: str, payload: object, *, host_policy=None, delivery_id=None, **_kwargs) -> None:
        calls.append((url, payload))

    monkeypatch.setattr(watch_deliveries, "deliver_pinned_webhook", _capture)
    return calls


def watch_client(store, settings: dict[str, str] | None = None) -> AsyncClient:
    """An AsyncClient over ``/v1/watches``, backed by ``store`` and ``settings``."""
    app = harness_app(watch_router)
    from tempfile import mkdtemp

    from crawlutron.storage.caller_key_store import CallerKeyStore

    app.state.caller_key_store = CallerKeyStore(mkdtemp() + "/keys.db")
    app.dependency_overrides[get_watch_store] = lambda: store
    app.dependency_overrides[get_settings] = lambda: CrawlerSettings.from_mapping(settings or {})
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def keyed_watches_client(store) -> AsyncClient:
    """An AsyncClient over ``/v1/watches`` as an authenticated keyed caller."""
    from crawlutron.models.caller_identity import CallerIdentity
    from crawlutron_rest.api.caller_auth import get_caller_identity

    client = watch_client(store)
    app = getattr(client._transport, "app", None)
    assert app is not None
    app.dependency_overrides[get_caller_identity] = lambda: CallerIdentity(
        caller_id="key_a", authenticated=True
    )
    return client


__all__ = [
    "ASGITransport",
    "AsyncClient",
    "CrawlClassification",
    "CrawlerSettings",
    "DEFAULT_TARGET",
    "UNRESTRICTED_HOST_POLICY",
    "WATCH_INTERVAL",
    "WATCH_WEBHOOK",
    "WatchSweeper",
    "WebhookTarget",
    "capture_announcements",
    "default_sweeper",
    "get_settings",
    "get_watch_store",
    "keyed_watches_client",
    "loopback_url",
    "register_watch",
    "stub_transient_failure",
    "sweeper_under",
    "watch_client",
    "watch_router",
    "watch_sweep",
]
