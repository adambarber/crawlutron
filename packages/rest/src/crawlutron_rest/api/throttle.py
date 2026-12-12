"""Unified throttle chokepoint (#941): one metering plane for every externally-reachable surface.

The anonymous key is the direct peer, or the X-Forwarded-For entry the declared hop count names;
the ledger fails closed at its cap. Residuals: proxy collapse and IPv6 /64 rotation (#741).
"""

from __future__ import annotations

import hashlib
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from fastapi.responses import JSONResponse

from crawlutron.service.errors import KeyVerifyThrottled
from crawlutron.service.meter_ledger import MeterLedger, register_shared_meter
from crawlutron.storage.coordination_store import atwin
from crawlutron.storage.coordination_throttle_store import CoordinationThrottleStore
from crawlutron.transport.freshness import default_clock
from crawlutron_rest.api.client_identity import metered_peer
from crawlutron_rest.api.credentials import is_operator, presented_key
from crawlutron_rest.api.throttle_store_ownership import admit_bound, drop_bound

__all__ = [
    "ANON_MAX_REQUESTS",
    "Throttle",
    "Throttled",
    "shared_throttle",
    "throttle_anonymous_surfaces",
]

# Anonymous: 120 req / 60s per IP, batch 8.
ANON_MAX_REQUESTS = 120
_ANON_WINDOW = 60.0
_ANON_CAP = 1024
_ANON_NO_CLIENT = "unknown"

# Key-verify: 5 failures / 300s -> 60s cooldown.
_KV_WINDOW = 300.0
_KV_COOLDOWN = 60.0
_KV_CAP = 1024
_ADMIN_NO_CLIENT = "unknown"


class Throttled(Exception):
    """Typed refusal: no getattr dance at the refuse site."""

    def __init__(
        self,
        refusal_status: int,
        refusal_code: str,
        refusal_message: str,
        refusal_window_seconds: float = 0.0,
    ) -> None:
        super().__init__(refusal_message)
        self.refusal_status = refusal_status
        self.refusal_code = refusal_code
        self.refusal_message = refusal_message
        self.refusal_window_seconds = refusal_window_seconds


@dataclass
class _AnonBucket:
    count: int
    window_started: float


@dataclass
class _KeyBucket:
    cooldown_until: float
    failures: int
    max_failures: int
    window_started: float


@dataclass
class _Reservation:
    window_started: float
    remaining: int


def _finite_wall(read: Callable[[], float]) -> Callable[[], float]:
    """Wrap a wall clock so no non-finite stamp can reach a persisted comparison."""

    def finite() -> float:
        now = read()
        if not math.isfinite(now):
            raise ValueError(f"throttle wall clock must be a finite wall-epoch instant, got {now!r}")
        return now

    return finite


class Throttle(MeterLedger):
    """Unified throttle: anonymous IP-bucket + key-verify failure ladder.

    Two ladders own two maps: an anonymous eviction can never reach a live
    key-verify cooldown, and each ladder keeps its own capacity policy.
    """

    MAX_FAILURES = 5
    IP_MAX_FAILURES = 5
    # The admin ladder's namespace; the per-remote scope rides the key (#1123).
    ADMIN_BUCKET = "admin"

    def __init__(
        self,
        *,
        clock=time.monotonic,
        # Persisted stamps are shared across boots, so they use the wall domain;
        # the in-memory hot path keeps its own monotonic clock, never mixed in.
        wall_clock: Callable[[], float] = default_clock,
        shared_db_path: str | Path | None = None,
    ) -> None:
        super().__init__(clock=clock)
        # Guarded once here: every store-bound door reads the same finite clock.
        self._wall_clock = _finite_wall(wall_clock)
        self._kv_buckets: OrderedDict[str, _KeyBucket] = self._buckets
        self._anon_buckets: OrderedDict[str, _AnonBucket] = OrderedDict()
        self._store: CoordinationThrottleStore | None = None
        self._shared_db_path: Path | None = None
        self._reservations: dict[str, _Reservation] = {}
        # Proven keys are verified identities, never guesses (#1342); the set
        # grows only with distinct keys actually verified this process.
        self._proven: set[str] = set()
        if shared_db_path is not None:
            self.bind_shared_db(shared_db_path)

    @property
    def shared(self) -> bool:
        return self._store is not None and self._shared_db_path is not None

    def bind_shared_db(self, db_path: str | Path) -> None:
        """Install a store for ``db_path``: the prior one is closed before it is replaced."""
        target = Path(db_path)
        if self._shared_db_path == target and self._store is not None:
            return
        replacement = CoordinationThrottleStore(target)
        with self._lock:
            prior = self._store
            if prior is not None:
                try:
                    prior.close()
                except BaseException as first:
                    try:
                        replacement.close()
                    except BaseException as cleanup:
                        raise first from cleanup
                    raise
            self._store = replacement
            self._shared_db_path = target
            self._clear_maps()
        admit_bound(self)

    def unbind_shared_db(self) -> None:
        """Close the shared store, then detach it: a failed close stays owned and retryable."""
        with self._lock:
            prior = self._store
            if prior is not None:
                prior.close()
            self._store = None
            self._shared_db_path = None
            self._clear_maps()
        drop_bound(self)

    # -- anonymous -----------------------------------------------------------

    def check_anon(self, remote: str | None) -> None:
        key = remote or _ANON_NO_CLIENT
        if self._store is None:
            self._anon_check(key)
        else:
            self._anon_check_shared(key)

    def _anon_check(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            bucket = self._anon_buckets.get(key)
            if bucket is None:
                bucket = self._anon_admit_new(key, now)
            else:
                self._anon_buckets.move_to_end(key)
                if now - bucket.window_started > _ANON_WINDOW:
                    bucket.count = 0
                    bucket.window_started = now
            bucket.count += 1
            if bucket.count > ANON_MAX_REQUESTS:
                self._refuse_anon()

    def _anon_admit_new(self, key: str, now: float) -> _AnonBucket:
        """Admit and register a fresh bucket for ``key``, or refuse when all windows are live.

        At the cap only expired windows are reclaimed; an active bucket is never
        evicted, so IP churn cannot reset a peer's spent budget into a fresh one.
        """
        while len(self._anon_buckets) >= _ANON_CAP:
            expired = next(
                (k for k, b in self._anon_buckets.items() if now - b.window_started > _ANON_WINDOW),
                None,
            )
            if expired is None:
                self._refuse_anon()
            del self._anon_buckets[expired]
        bucket = _AnonBucket(count=0, window_started=now)
        self._anon_buckets[key] = bucket
        return bucket

    def _consume_res(self, key: str, now: float) -> bool | None:
        with self._lock:
            r = self._reservations.get(key)
            if r is None or now - r.window_started > _ANON_WINDOW:
                self._reservations.pop(key, None)
                return None
            if r.remaining <= 0:
                self._reservations.pop(key, None)
                return None
            r.remaining -= 1
            if r.remaining == 0:
                self._reservations.pop(key, None)
            return True

    def _anon_check_shared(self, key: str) -> None:
        # The reservation paces this process (monotonic); the window is shared, so
        # it is decided in the wall domain a sibling boot or restart reads.
        if self._consume_res(key, self._clock()):
            return
        store = self._require_store()
        granted, _, res = store.reserve_anonymous(
            key,
            now=self._wall_clock(),
            window_seconds=_ANON_WINDOW,
            max_requests=ANON_MAX_REQUESTS,
        )
        self._save_reservation(key, granted, res)
        if not granted:
            self._refuse_anon()

    def _refuse_anon(self) -> NoReturn:
        from crawlutron.runtime.metrics import get_metrics

        get_metrics().record_anonymous_throttle_refusal()
        raise Throttled(429, "anonymous_throttled", "Too many requests; retry later", _ANON_WINDOW)

    # -- key-verify ----------------------------------------------------------

    def check(self, presented: str, remote: str | None = None) -> None:
        key = self._key_for(presented)
        self._kv_check(key)
        if remote is not None and key not in self._proven:
            self._kv_check(self._ip_key_for(remote))

    def record_failure(self, presented: str, remote: str | None = None) -> None:
        self._kv_record_fail(self._key_for(presented), self.MAX_FAILURES)
        if remote is not None:
            self._kv_record_fail(self._ip_key_for(remote), self.IP_MAX_FAILURES)

    def record_success(self, presented: str, remote: str | None = None) -> None:
        key = self._key_for(presented)
        self._kv_clear_sync(key)
        with self._lock:
            self._proven.add(key)

    def _kv_clear_sync(self, key: str) -> None:
        if self._store is None:
            with self._lock:
                self._kv_buckets.pop(key, None)
        else:
            self._store.record_key_success(key)

    def _kv_check(self, key: str) -> None:
        store = self._store
        if store is not None:
            # The persisted cooldown is shared across boots: wall against wall.
            cooling, _ = store.check_key_bucket(key, now=self._wall_clock())
            if cooling:
                self._trip_kv()
            return
        with self._lock:
            bucket = self._kv_buckets.get(key)
            if bucket is None:
                return
            self._kv_buckets.move_to_end(key)
            now = self._clock()
        # Fail closed like the store: not-yet-expired OR unordered reads as cooling.
        if not (bucket.cooldown_until <= now):
            self._trip_kv()

    def _trip_kv(self) -> None:
        from crawlutron.runtime.metrics import get_metrics

        get_metrics().record_key_verify_throttle_trip()
        raise KeyVerifyThrottled()

    def _kv_record_fail(self, key: str, max_failures: int) -> None:
        if self._store is not None:
            self._store.record_key_failure(
                key,
                now=self._wall_clock(),
                max_failures=max_failures,
                failure_window_seconds=_KV_WINDOW,
                cooldown_seconds=_KV_COOLDOWN,
                bucket_capacity=_KV_CAP,
            )
            return
        with self._lock:
            now = self._clock()
            bucket = self._kv_get_or_mint(key, now, max_failures)
            if bucket.cooldown_until and bucket.cooldown_until <= now:
                bucket.failures = 0
                bucket.window_started = now
                bucket.cooldown_until = 0.0
            self._kv_record_into(bucket, now)

    def _kv_get_or_mint(self, key: str, now: float, max_failures: int) -> _KeyBucket:
        bucket = self._kv_buckets.get(key)
        if bucket is not None:
            self._kv_buckets.move_to_end(key)
            return bucket
        self._kv_evict_lru(now)
        bucket = _KeyBucket(cooldown_until=0.0, failures=0, max_failures=max_failures, window_started=now)
        self._kv_buckets[key] = bucket
        return bucket

    def _kv_evict_lru(self, now: float) -> None:
        while len(self._kv_buckets) >= _KV_CAP:
            lru = next(
                (k for k, b in self._kv_buckets.items() if b.cooldown_until <= now),
                None,
            )
            if lru is None:
                # Every bucket still cools: the cap still binds, so give up the
                # soonest-expiring cooldown rather than grow an attacker-driven map.
                lru = min(self._kv_buckets, key=lambda k: self._kv_buckets[k].cooldown_until)
            del self._kv_buckets[lru]

    def _kv_record_into(self, bucket: _KeyBucket, now: float) -> None:
        if now - bucket.window_started > _KV_WINDOW:
            bucket.failures = 0
            bucket.window_started = now
        bucket.failures += 1
        if bucket.failures >= bucket.max_failures:
            bucket.cooldown_until = now + _KV_COOLDOWN

    # -- admin ---------------------------------------------------------------

    def check_admin(self, remote: str | None = None) -> None:
        self._kv_check(self._admin_key_for(remote))

    def record_admin_failure(self, remote: str | None = None) -> None:
        from crawlutron.runtime.metrics import get_metrics

        get_metrics().record_admin_auth_failure()
        self._kv_record_fail(self._admin_key_for(remote), self.MAX_FAILURES)

    def record_admin_success(self, remote: str | None = None) -> None:
        self._kv_clear_sync(self._admin_key_for(remote))

    # -- lifecycle -----------------------------------------------------------

    def residence(self) -> int:
        with self._lock:
            store = self._store
        if store is None:
            return len(self._anon_buckets) + len(self._kv_buckets)
        return store.count_buckets("key_verify") + store.count_buckets("anonymous")

    def _clear_maps(self) -> None:
        """Drop both ladders and their reservations; the caller holds the lock."""
        self._kv_buckets.clear()
        self._anon_buckets.clear()
        self._reservations.clear()

    def _reset(self) -> None:
        with self._lock:
            self._clear_maps()
            self._proven.clear()
            store = self._store
        if store is not None:
            store.clear_kind("key_verify")
            store.clear_kind("anonymous")

    def _has(self) -> bool:
        with self._lock:
            if self._anon_buckets or self._kv_buckets or self._reservations:
                return True
            store = self._store
        if store is not None:
            return store.count_buckets("key_verify") > 0 or store.count_buckets("anonymous") > 0
        return False

    # -- helpers -------------------------------------------------------------

    def _key_for(self, presented: str) -> str:
        return hashlib.sha256(presented.encode("utf-8")).hexdigest()

    def _ip_key_for(self, remote: str) -> str:
        return f"ip:{remote}"

    def _admin_key_for(self, remote: str | None) -> str:
        """The admin ladder's per-remote scope; one fixed bucket when unknown."""
        return f"{self.ADMIN_BUCKET}:{remote or _ADMIN_NO_CLIENT}"

    def _require_store(self) -> CoordinationThrottleStore:
        store = self._store
        if store is None:
            raise RuntimeError("shared throttle store is not bound")
        return store

    def _save_reservation(self, key: str, granted: bool, remaining: int) -> None:
        """Hold this process's unpaid batch, stamped on its own monotonic timeline."""
        with self._lock:
            if granted and remaining > 1:
                self._reservations[key] = _Reservation(window_started=self._clock(), remaining=remaining - 1)
            else:
                self._reservations.pop(key, None)

    # -- async twins (generated from sync) -----------------------------------

    acheck_anon = atwin(check_anon)
    acheck = atwin(check)
    arecord_failure = atwin(record_failure)
    arecord_success = atwin(record_success)
    acheck_admin = atwin(check_admin)
    arecord_admin_failure = atwin(record_admin_failure)
    arecord_admin_success = atwin(record_admin_success)
    aresidence = atwin(residence)


_SHARED = Throttle()


def shared_throttle() -> Throttle:
    """Access the single process-wide throttle singleton."""
    return _SHARED


# #1123: the reset closes every shared store left bound, including the app's.
# The closing doors live in throttle_store_ownership.py, registered at import.
register_shared_meter(__name__, _SHARED)

# -- anonymous middleware ----------------------------------------------------

METERED_PREFIXES = ("/docs", "/redoc")
METERED_EXACT = ("/mcp",)
_OPERATOR_METERED_EXACT = ("/metrics",)


async def throttle_anonymous_surfaces(request, call_next):
    path = request.url.path
    if await _verified(request):
        return await call_next(request)
    if path in _OPERATOR_METERED_EXACT and is_operator(request):
        return await call_next(request)
    try:
        await shared_throttle().acheck_anon(metered_peer(request))
    except Throttled as t:
        return _refuse(path, t)
    return await call_next(request)


def _request_state(request) -> object | None:
    """Return request.app.state, or None when unavailable."""
    app = request.scope.get("app")
    if app is None:
        return None
    return getattr(app, "state", None)


async def _verified(request) -> bool:
    """Whether the request presents a verified key body, cheaply.
    A verified body skips the bucket; a live id with a wrong body still consumes it.
    """
    state = _request_state(request)
    if state is None:
        return False
    store = getattr(state, "caller_key_store", None)
    if store is None:
        return False
    return await store.akey_body_proven(presented_key(request) or "")


def _refuse(path: str, t: Throttled) -> JSONResponse:
    from crawlutron_mcp.constants import RATE_LIMITED
    from crawlutron_mcp.protocol import error_response
    from crawlutron_rest.api.exceptions import error_envelope

    if path in METERED_EXACT:
        content: object = error_response(None, RATE_LIMITED, t.refusal_message)
    else:
        content = error_envelope(t.refusal_code, t.refusal_message)
    return JSONResponse(
        status_code=t.refusal_status,
        headers={"Retry-After": str(int(t.refusal_window_seconds))},
        content=content,
    )
