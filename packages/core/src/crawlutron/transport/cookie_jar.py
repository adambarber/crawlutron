"""Owns namespaced persistent cookie storage and cookie context state.

reads time.time() for cookie expiry

wall-consumer
"""

from __future__ import annotations

import contextvars
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from http import cookiejar as _cookiejar_module
from http.cookiejar import Cookie, DefaultCookiePolicy
from http.cookiejar import CookieJar as StdCookieJar
from typing import TYPE_CHECKING, cast

from crawlutron.runtime import process_state
from crawlutron.safety.json_safe import dump_json, parse_stored_json
from crawlutron.storage.coordination_cookies import DEFAULT_MAX_HOSTS_PER_NAMESPACE
from crawlutron.storage.coordination_store import atwin
from crawlutron.storage.safe_db import read_closed_as
from crawlutron.transport.cookie_records import (
    CookieRecord,
    host_cookie,
    live_records,
    load_record,
    record_expired,
)
from crawlutron.transport.cookie_store import InMemoryCookieStore
from crawlutron.transport.header_carrier import cookie_header_request
from safe_url.address_class import AddressClass, classify
from safe_url.normalized_url import NormalizedUrl
from safe_url.registrable_domain import is_public_suffix
from safe_url.url_redaction import redact_urls_in_text

if TYPE_CHECKING:
    from urllib.request import Request

    from crawlutron.storage.coordination_cookies import SharedCookieStore

# typeshed omits this stdlib parser; vars() reads it without tripping the mypy attr check or B009.
_parse_ns_headers = cast(
    "Callable[[list[str]], list[list[tuple[str, str | float | None]]]]",
    vars(_cookiejar_module)["parse_ns_headers"],
)

# Per-request cookie namespace set by ``crawl_request``; its operator-facing
# limits live in the module docstring, not here.
COOKIE_NAMESPACE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "crawlutron_cookie_namespace", default=""
)

# Cap on distinct (namespace, host) cookie slots PER NAMESPACE: each tenant's
# budget is independent, so one crawl cannot evict another's. Kept on the store.
COOKIE_JAR_MAX_HOSTS_PER_NAMESPACE = DEFAULT_MAX_HOSTS_PER_NAMESPACE

# The tombstone reap window: deletions propagate for this long, then
# their own writer prunes them. Same order as the DNS cache's 60s union window.
TOMBSTONE_WINDOW_SECONDS = 60.0

_logger = logging.getLogger(__name__)

#: Why a stored cookie record was refused. Counted per jar instance so a corrupt
#: row is named and attributed instead of dropped in silence.
_REASON_EXPIRY = "expiry"
_REJECTION_REASONS: tuple[str, ...] = (_REASON_EXPIRY,)


__all__ = [
    "COOKIE_JAR_MAX_HOSTS_PER_NAMESPACE",
    "COOKIE_NAMESPACE",
    "CookieJar",
    "MAX_COOKIE_LIFETIME_SECONDS",
    "RecordingSendPolicy",
    "TOMBSTONE_WINDOW_SECONDS",
    "cookie_from",
    "global_cookie_jar",
    "sendable_cookie_header",
    "set_global_cookie_jar",
]


class RecordingSendPolicy(DefaultCookiePolicy):
    """The send policy (RFC 6265, DomainStrict host-only pin, rfc2965 off) with a
    memory of what it accepted: ``return_ok`` is the final send gate stdlib
    matching applies, so its acceptances are what the request carried.
    """

    def __init__(self) -> None:
        super().__init__(rfc2965=False, strict_ns_domain=DefaultCookiePolicy.DomainStrict)
        self.accepted: list[Cookie] = []

    def return_ok(self, cookie: Cookie, request: Request) -> bool:
        ok = super().return_ok(cookie, request)
        if ok:
            self.accepted.append(cookie)
        return ok


class CookieJar:
    """Cookie storage per-domain, optionally shared across worker processes, merged
    into Set-Cookie/Cookie headers across page loads. With a ``store`` the shared
    table is the single source of truth; a caller ``namespace`` isolates cookies between concurrent callers.
    """

    def __init__(self, store: SharedCookieStore | None = None) -> None:
        self._store = store
        # The process-local medium owns the lock discipline for every op; the
        # jar holds no lock of its own (one thread-safe guard, never two).
        self._inmemory = InMemoryCookieStore(max_hosts_per_namespace=COOKIE_JAR_MAX_HOSTS_PER_NAMESPACE)
        # (namespace, slot host) -> {name: deleted_at epoch}: the tombstones
        # this jar wrote, pruned after the union window.
        self._deleted: dict[tuple[str, str], dict[str, float]] = {}
        # Guards every _deleted access and the refusal counters; acquired before
        # the medium lock, never the reverse (_deleted_lock -> medium lock).
        self._deleted_lock = threading.Lock()
        #: Refused stored records by reason: a silent drop is what hid them.
        self.rejected_records: dict[str, int] = {reason: 0 for reason in _REJECTION_REASONS}
        self.last_rejection: str | None = None

    @property
    def store(self) -> SharedCookieStore | None:
        """The shared table this jar reads and writes, or None when it is process-local.
        Which of the two decides whether a cookie set by one worker is visible to
        another, so it is answerable without reaching into the instance.
        """
        return self._store

    @property
    def _medium(self) -> SharedCookieStore | InMemoryCookieStore:
        """The one store-vs-memory decision; every cookie op dispatches through it."""
        return self._store if self._store is not None else self._inmemory

    def holds_cookies(self) -> bool:
        """Whether the installed medium holds any cookie, store-backed or process-local."""
        return self._medium.has_cookies()

    def add_cookie_header(self, url: NormalizedUrl, set_cookie_header: str, *, namespace: str = "") -> None:
        """Parse one ``Set-Cookie`` header and store the cookie with its RFC 6265 attributes.

        ``namespace`` isolates concurrent callers; the slot is the cookie's own
        domain, so a Domain-scoped cookie travels with it and a deletion tombstone lands on the live entry.
        """
        parsed = _parse_set_cookie(set_cookie_header, url)
        if parsed is None:
            return
        name, record = parsed
        payload = {name: dump_json(record)}
        key = (namespace or "", record["domain"])
        with self._deleted_lock:
            if record["value"] == "":
                self._deleted.setdefault(key, {})[name] = time.time()
            else:
                self._deleted.get(key, {}).pop(name, None)
        self._medium.merge(key[0], key[1], payload)

    def cookie_header_for(self, url: NormalizedUrl, *, namespace: str = "") -> str:
        """Return a ``Cookie`` header for the given URL under RFC 6265 send rules.

        ``namespace`` mirrors :meth:`add_cookie_header`; empty is the shared default.
        Slots whose cookies the answer carried are marked recently used.
        """
        ns = namespace or ""
        records = self._records_for(ns)
        header, contributors = sendable_cookie_header(records, url, on_refused=self._note_rejection)
        self._prune_deleted()
        for host in contributors:
            self._medium.touch(ns, host)
        return header

    def _records_for(self, namespace: str) -> list[tuple[str, str, CookieRecord]]:
        """Every live record in one namespace as (name, slot host, record)."""
        return list(live_records(self._medium.slots_for_namespace(namespace), time.time()))

    def _note_rejection(self, reason: str) -> None:
        """Count one refused cookie record and name it; the record's value is never logged.

        The atwin twins call this from worker threads, so the read-increment-write
        runs under the jar lock: an unguarded one loses increments and logs twice.
        """
        with self._deleted_lock:
            self.rejected_records[reason] += 1
            first = self.rejected_records[reason] == 1
            self.last_rejection = reason
        if first:
            _logger.warning("cookie_record_refused", extra={"reason": redact_urls_in_text(reason)})

    # One async twin for the one door async crawl frames await, derived
    # from the sync method: the fetch tails' Set-Cookie path never holds the loop.
    aadd_cookie_header = atwin(add_cookie_header)

    # The redirect re-attach's door, same declared direction: the cross-origin hop
    # reads the jar (SQLite under the store lock) from a fetcher's redirect loop.
    acookie_header_for = atwin(cookie_header_for)

    def _prune_deleted(self, *, now: float | None = None) -> None:
        """Reap this jar's tombstones older than TOMBSTONE_WINDOW_SECONDS.

        The medium decides which records survive under its own lock, so a
        concurrent write is never lost to a wholesale slot replace (#1777).
        """
        with self._deleted_lock:
            if not self._deleted:
                return
            clock = time.time() if now is None else now
            for (ns, host), deleted in list(self._deleted.items()):
                expired = [n for n, at in deleted.items() if clock - at >= TOMBSTONE_WINDOW_SECONDS]
                if not expired:
                    continue

                def keep(name: str, payload: str) -> bool:
                    record = load_record(payload)
                    return record is not None and not record_expired(record, clock)

                remaining = self._medium.retain(ns, host, keep)
                if not remaining:
                    self._deleted.pop((ns, host), None)
                    continue
                for name in expired:
                    deleted.pop(name, None)
                if not deleted:
                    self._deleted.pop((ns, host), None)

    def clear(self, *, namespace: str = "") -> None:
        """Clear one namespace -- ``""`` is the anonymous one, so keyed tenants survive."""
        self._medium.clear(namespace or "")

    def clear_all(self) -> None:
        """Clear every namespace; the explicit delete-everything path."""
        self._medium.clear_all()

    def import_file_into(self, path: str) -> None:
        """Merge a legacy JSON jar's shared namespace into this jar; the file format
        is read here and nowhere else, so a store migration cannot drift from the
        export format. A missing or corrupt file is a no-op.
        """
        for host, cookies in self._read_legacy_file(path).items():
            records = {name: dump_json(host_cookie(host, value)) for name, value in cookies.items()}
            self._medium.merge("", host, records)

    @classmethod
    def import_from_file(cls, path: str) -> CookieJar:
        """Load a JSON file into a memory-backed jar. Empty if missing/invalid."""
        jar = cls()
        jar.import_file_into(path)
        return jar

    @staticmethod
    def _read_legacy_file(path: str) -> dict[str, dict[str, str]]:
        if not os.path.exists(path):
            return {}
        try:
            with open(path, encoding="utf-8") as f:
                data = parse_stored_json(f.read())
        except Exception:
            return {}  # corrupted file -> nothing to import
        if not isinstance(data, dict):
            return {}
        return {
            domain: cast(dict[str, str], cookies)
            for domain, cookies in data.items()
            if isinstance(domain, str) and isinstance(cookies, dict)
        }


def _parse_set_cookie(header: str, url: NormalizedUrl) -> tuple[str, CookieRecord] | None:
    """Turn one Set-Cookie header into a (name, record) to store, or None.

    Tokenizing is stdlib ``parse_ns_headers``; the domain/path/expiry assembly
    pins RFC 6265 5.1/5.2/5.3, stated test by test in test_cookie_semantics.py.
    """
    pairs = _ns_pairs(header)
    if pairs is None:
        return None
    (name, value), *raw_attrs = pairs
    if not name or not isinstance(value, str):
        return None
    attrs = dict(raw_attrs)
    if (resolved := _cookie_domain(attrs, url)) is None:
        return None
    domain, host_only = resolved
    secure = "secure" in attrs
    if secure and url.scheme != "https":
        # RFC 6265bis 5.5: Secure cookies are refused over plain HTTP.
        return None
    path = str(attrs["path"]) if attrs.get("path") else _default_path(url)
    return name, CookieRecord(
        value=value, domain=domain, path=path, secure=secure, expires=_expiry(attrs), host_only=host_only
    )


def _ns_pairs(header: str) -> list[tuple[str, str | float | None]] | None:
    """The stdlib Netscape parse of one Set-Cookie header; None when unusable."""
    try:
        parsed = _parse_ns_headers([header])
    except Exception:
        return None
    if not parsed:
        return None
    pairs = parsed[0]
    return pairs if pairs else None


def _cookie_domain(attrs: dict[str, str | float | None], url: NormalizedUrl) -> tuple[str, bool] | None:
    """The storage domain with its host-only pin (5.3 steps 4-6), or None to refuse."""
    domain_attr = attrs.get("domain")
    if not isinstance(domain_attr, str) or not domain_attr:
        return url.host.lower(), True
    domain = domain_attr.lstrip(".").lower()
    if is_public_suffix(domain):  # 6265bis 5.3: only the request host stays, host-only
        return (domain, True) if domain == url.host.lower() else None
    return (domain, False) if _domain_matches(url.host, domain) else None


def _domain_matches(host: str, domain: str) -> bool:
    """RFC 6265 5.1.3: string-equal, or a dot-suffix of a non-IP host."""
    host, domain = host.lower(), domain.lower()
    if host == domain:
        return True
    return host.endswith(f".{domain}") and not _is_ip_host(host)


def _is_ip_host(host: str) -> bool:
    """A dotted-numeric or IPv6 literal host is an IP address: no suffix matching."""
    return classify(host) is not AddressClass.NOT_AN_ADDRESS


def _default_path(url: NormalizedUrl) -> str:
    """RFC 6265 5.1.4: the request path up to, but not including, the last '/'."""
    path = url.path or "/"
    if not path.startswith("/"):
        return "/"
    cut = path.rfind("/")
    return path[:cut] if cut > 0 else "/"


def _expiry(attrs: dict[str, str | float | None]) -> float | None:
    """RFC 6265 5.2.1/5.2.2: max-age wins; zero or a past date means now.
    A malformed max-age is ignored (the attribute does not apply), so a remote
    server cannot fail our fetch with a bad header value."""
    max_age = attrs.get("max-age")
    if isinstance(max_age, str):
        seconds = _max_age_seconds(max_age)
        if seconds is not None:
            # wall: RFC 6265 cookie epochs are wall instants by spec.
            return 0.0 if seconds <= 0 else _capped_expiry(time.time() + seconds)
    expires = attrs.get("expires")
    if isinstance(expires, (int, float)):
        return _capped_expiry(float(expires))
    return None


# RFC 6265bis 4.1.2.2/5.5: no cookie outlives this, whichever attribute set it.
MAX_COOKIE_LIFETIME_SECONDS = 400 * 24 * 60 * 60


def _capped_expiry(expiry: float) -> float:
    """The expiry the RFC allows: never past now + MAX_COOKIE_LIFETIME_SECONDS.

    A 40-digit Max-Age otherwise parses fine (Python integers are unbounded) and
    pins a cookie in the caller's jar for ever."""
    return min(expiry, time.time() + MAX_COOKIE_LIFETIME_SECONDS)


def _max_age_seconds(raw: str) -> int | None:
    """RFC 6265 5.2.2: the first character must be a DIGIT or '-'; anything else
    is non-conformant and ignored. Python integers are unbounded, so any digit
    string parses; the lifetime cap lives on ``_capped_expiry``."""
    text = raw.strip()
    if not text or text[0] not in "-0123456789":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def sendable_cookie_header(
    records: list[tuple[str, str, CookieRecord]],
    url: NormalizedUrl,
    *,
    on_refused: Callable[[str], None] | None = None,
) -> tuple[str, set[str]]:
    """The Cookie header RFC 6265 5.4 allows for ``url``, longest path first.

    Matching and ordering delegate to stdlib http.cookiejar; contributors
    come back as the policy's acceptances, not header-carried names.
    """
    policy = RecordingSendPolicy()
    jar = StdCookieJar(policy=policy)
    slots: dict[int, str] = {}
    for name, slot, record in sorted(records, key=lambda item: -len(item[2]["path"])):
        cookie = cookie_from(name, record, on_refused=on_refused)
        slots[id(cookie)] = slot
        jar.set_cookie(cookie)
    request = cookie_header_request(url.raw)
    jar.add_cookie_header(cast("Request", request))  # HeaderCarrier provides the stdlib duck-type boundary
    header = request.get_header("Cookie") or ""
    return header, {slots[id(cookie)] for cookie in policy.accepted}


def _stdlib_expiry(expires: float | None, *, on_refused: Callable[[str], None] | None) -> int | None:
    """The stdlib's integer expiry, or None (a session cookie) with the refusal named."""
    if expires is None:
        return None
    try:
        # The stdlib Cookie re-converts the int through float, so the FLOAT
        # conversion is the test: int(10**400) succeeds and crashes one line later.
        if math.isfinite(float(expires)):
            return int(expires)
    except (TypeError, ValueError, OverflowError):
        pass
    if on_refused is not None:
        on_refused(_REASON_EXPIRY)
    return None


def cookie_from(
    name: str, record: CookieRecord, *, on_refused: Callable[[str], None] | None = None
) -> Cookie:
    """The stdlib Cookie shape for one record, mirroring its attributes.

    An expiry the stdlib's integer field cannot hold soft-fails to a session
    cookie and is reported by reason -- never by value.
    """
    expires = _stdlib_expiry(record["expires"], on_refused=on_refused)
    domain_specified = not record["host_only"]
    return Cookie(
        version=0,
        name=name,
        value=record["value"],
        port=None,
        port_specified=False,
        domain=record["domain"],
        domain_specified=domain_specified,
        domain_initial_dot=domain_specified,
        path=record["path"],
        path_specified=True,
        secure=record["secure"],
        expires=expires,
        discard=expires is None,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


# Module-level cookie jar for persistent cross-request cookie storage.
_GLOBAL_COOKIE_JAR = CookieJar()


def global_cookie_jar() -> CookieJar:
    """The process-wide jar shared with request profiles; swap for tests."""
    return _GLOBAL_COOKIE_JAR


def set_global_cookie_jar(jar: CookieJar) -> None:
    """Rebind the process-wide jar; the lifespan installs the disk-backed one."""
    global _GLOBAL_COOKIE_JAR
    _GLOBAL_COOKIE_JAR = jar


def _reset() -> None:
    """Drop the process cookie jar and clear the per-request namespace."""
    # Rebuild, not merely clear: a swapped-in double must not stay installed
    # after the reset -- the engine's reset door rebuilds its objects the same way.
    global _GLOBAL_COOKIE_JAR
    _GLOBAL_COOKIE_JAR = CookieJar()
    COOKIE_NAMESPACE.set("")


def _has() -> bool:
    """Whether the installed medium holds a cookie, or a request namespace is selected."""
    # Ask the medium actually installed: a store-backed jar keeps nothing in
    # its process-local buffer, so reading that reported a full store as clean.
    held = read_closed_as(lambda: _GLOBAL_COOKIE_JAR.holds_cookies(), closed=False)
    return held or COOKIE_NAMESPACE.get() != ""


process_state.register(__name__, _reset, _has)
