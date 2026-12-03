from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from urllib.parse import urlsplit

from crawlutron.config.env import get_mapping_float, get_mapping_int, in_range, parse_bool_value
from crawlutron.config.settings_shapes import (
    BrowserFields,
    CoreFields,
    ExtractionFields,
    OpsFields,
    PersistenceFields,
    PolicyFields,
    RetentionFields,
    SearchFields,
    TransportFields,
)
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.runtime.pressure_sizing import (
    derive_browser_pool_size,
    derived_global_concurrency,
    max_http_concurrency_for,
)
from crawlutron.runtime.resource_budget import MAX_OPERATOR_CONCURRENCY, doc_worker_count
from crawlutron.vocabulary.limits import (
    DEFAULT_CHALLENGE_WAIT_SECONDS,
    DEFAULT_COOKIE_HARVEST_TIMEOUT_SECONDS,
    DEFAULT_EXTRACTION_DOC_ACQUIRE_TIMEOUT,
    DEFAULT_EXTRACTION_DOC_TIMEOUT,
    DEFAULT_EXTRACTION_MAX_MARKDOWN,
    DEFAULT_EXTRACTION_SELECTOR_TIMEOUT,
    DEFAULT_LAZY_SCROLL_DELAY_SECONDS,
    DEFAULT_LAZY_SCROLL_STEPS,
    DEFAULT_MAX_BROWSER_RENDERS,
    DEFAULT_MAX_CONCURRENT_PAGES,
    DEFAULT_MAX_RETRIES,
    MAX_HTTP_TIMEOUT_SECONDS,
    MAX_RETRIES,
    MAX_TOMBSTONE_GRACE_SECONDS,
)
from crawlutron_admit.sensing.pressure_memory import read_memory_stats

# Connection-pool sizing bound to the SAME RAM-derived HTTP concurrency the
# weighted admission allows (max_http_concurrency_for), so the two cannot diverge.
_DEF_MB = 1024 * 1024


def default_http_max_connections() -> int:
    try:
        limit = read_memory_stats().total_bytes or (4 * _DEF_MB * 1024)
    except Exception:
        limit = 4 * _DEF_MB * 1024
    # Floor of 100 keeps a usable pool on tiny/unlimited boxes; the derived value
    # (3 GiB -> 139) is the admission's real HTTP concurrency.
    return max(
        100,
        max_http_concurrency_for(
            limit,
            derive_browser_pool_size(limit),
            doc_workers=doc_worker_count(),
        ),
    )


def default_http_keepalive() -> int:
    # Keepalive tracks the connection ceiling (half), bounded for sanity.
    return max(20, min(128, default_http_max_connections() // 2))


ENVIRONMENT_FIELD_ALIASES: dict[str, str] = {
    "browser_cookie_harvest_timeout_seconds": "CRAWLUTRON_COOKIE_HARVEST_TIMEOUT_SECONDS",
    "browser_lazy_scroll_delay_seconds": "CRAWLUTRON_LAZY_SCROLL_DELAY_SECONDS",
    "browser_lazy_scroll_steps": "CRAWLUTRON_LAZY_SCROLL_STEPS",
    "log_file_backup_count": "CRAWLUTRON_LOG_BACKUP_COUNT",
    "log_file_path": "CRAWLUTRON_LOG_FILE",
    "log_file_max_bytes": "CRAWLUTRON_LOG_MAX_BYTES",
}


@dataclass(frozen=True)
class CrawlerSettings:
    # Loopback by default: the service has no caller authentication, and a
    # container deployment must set 0.0.0.0 explicitly (compose does, gated).
    host: str = "127.0.0.1"
    # default_factory, not 4: the per-crawl budget is the box's RAM capacity, so a
    # big host is not throttled to a small one's concurrency.
    global_concurrency: int = field(default_factory=derived_global_concurrency)
    per_domain_concurrency: int = 2
    per_domain_delay_ms: int = 500
    max_batch_size: int = 50
    default_timeout_seconds: int = 30
    default_max_retries: int = DEFAULT_MAX_RETRIES
    respect_robots: bool = True
    allowed_hosts: str = ""
    denied_hosts: str = ""
    # Destination ports: 80/443 stay reachable and the default deny set is the
    # database/cache/admin services, so a public host on 6379 cannot be dialled.
    allowed_ports: str = ""
    denied_ports: str = ""
    log_level: str = "info"
    log_file_path: str = "./logs/crawlutron.jsonl"
    log_file_max_bytes: int = 10 * 1024 * 1024
    log_file_backup_count: int = 3
    cache_dir: str = "./cache"
    cache_ttl_seconds: int = 3600
    # Opt-in disk content cache. Disabled by default so per-URL content is
    # always freshly fetched unless explicitly enabled (e.g. in the container image).
    content_cache_enabled: bool = False
    # Adaptive throttling: per-domain delay is driven by observed latency.
    adaptive_throttling: bool = True
    adaptive_min_delay: float = 0.5
    adaptive_max_delay: float = 10.0
    adaptive_latency_factor: float = 1.0
    cookie_persistence_enabled: bool = False
    cookie_jar_path: str = "./cache/cookie_jar.json"
    # default_factory, not a class-body call: the derivation reads the memory
    # limit, so a class-body call froze import-time I/O as the ceiling forever.
    http_max_connections: int = field(default_factory=default_http_max_connections)
    http_max_keepalive: int = field(default_factory=default_http_keepalive)
    http_keepalive_expiry: float = 60.0
    # Browser runtime limits, centralized so they share the env mapping and are
    # visible in the capabilities config surface.
    max_browser_renders: int = DEFAULT_MAX_BROWSER_RENDERS
    max_concurrent_pages: int = DEFAULT_MAX_CONCURRENT_PAGES
    challenge_wait_seconds: int = DEFAULT_CHALLENGE_WAIT_SECONDS
    # Browser fixed-overhead knobs (defaults equal the built-in behavior); the
    # per-request browser_profile keys override them per render.
    browser_lazy_scroll_steps: int = DEFAULT_LAZY_SCROLL_STEPS
    browser_lazy_scroll_delay_seconds: float = DEFAULT_LAZY_SCROLL_DELAY_SECONDS
    browser_cookie_harvest_timeout_seconds: float = DEFAULT_COOKIE_HARVEST_TIMEOUT_SECONDS
    # Extraction deadlines, centralized like the browser ones so a caller can
    # construct one instead of an operator moving a module constant before start.
    extraction_doc_timeout: float = DEFAULT_EXTRACTION_DOC_TIMEOUT
    extraction_selector_timeout: float = DEFAULT_EXTRACTION_SELECTOR_TIMEOUT
    extraction_doc_acquire_timeout: float = DEFAULT_EXTRACTION_DOC_ACQUIRE_TIMEOUT
    extraction_max_markdown: int = DEFAULT_EXTRACTION_MAX_MARKDOWN
    # Search provider configuration (POST /v1/search): "auto" picks the first
    # configured keyed provider, falling back to keyless DuckDuckGo HTML.
    search_provider: str = "auto"
    tavily_api_key: str = field(repr=False, default="")
    brave_api_key: str = field(repr=False, default="")
    serper_api_key: str = field(repr=False, default="")
    search_limit_default: int = 5
    search_limit_max: int = 20
    search_timeout_seconds: int = 15
    # Operator token gating /v1/keys issuance, listing, and revocation. Empty
    # disables the HTTP surface for key management (no token, no minting).
    key_admin_token: str = field(repr=False, default="")
    # Shared HMAC key for outbound webhook signatures; empty disables signing.
    webhook_secret: str = field(repr=False, default="")
    # Cookie-at-rest encryption key; empty refuses to persist cookie state
    # rather than storing it verbatim (plaintext session replay is a breach).
    cookie_encryption_key: str = field(repr=False, default="")
    # Per-caller watch cap: registration refuses past this many live watches for
    # one owner; the anonymous bucket shares one finite allowance.
    max_watches_per_caller: int = 100
    # Retention sweep grace: tombstones reclaimed this many seconds after
    # deletion. 86400s (24h) is our stated retention promise.
    retention_sweep_grace_seconds: int = 86400
    # Operator knobs parsed once here; they used to be raw env reads in service/transport.
    max_webhook_size: int = 10_485_760
    user_agent: str = ""
    headless: bool = True
    warmup_urls: tuple[str, ...] = ()
    # Operator-configured egress proxy endpoint. Empty → in-process loopback
    # listener; configured → use that sidecar and do not start a listener.
    egress_proxy_url: str = ""

    @classmethod
    def from_mapping(cls, values: Mapping[str, str] | None = None) -> CrawlerSettings:
        """Build settings from a mapping (os.environ by default); explicit mapping refuses unknown keys."""
        source = os.environ if values is None else values
        if values is not None:
            unknown = sorted(set(values) - RECOGNIZED_SETTING_KEYS)
            if unknown:
                raise ValueError("unknown setting keys: " + ", ".join(unknown))
        return cls(
            **_core_fields(cls, source),
            **_policy_fields(cls, source),
            **_persistence_fields(cls, source),
            **_transport_fields(cls, source),
            **_browser_fields(cls, source),
            **_extraction_fields(cls, source),
            **_search_fields(cls, source),
            **_retention_fields(cls, source),
            **_ops_fields(cls, source),
        )


# Recognized keys: readers' consumed keys minus alias-source field forms they
# never read, plus alias targets they do. Alias-source field forms are unknown.
RECOGNIZED_SETTING_KEYS: frozenset[str] = frozenset(
    {f"CRAWLUTRON_{f.name.upper()}" for f in fields(CrawlerSettings)}
    - {f"CRAWLUTRON_{f.name.upper()}" for f in fields(CrawlerSettings) if f.name in ENVIRONMENT_FIELD_ALIASES}
    | set(ENVIRONMENT_FIELD_ALIASES.values())
)


def _core_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> CoreFields:
    """Host, global/per-domain concurrency, batch size, timeout and retry ceilings."""
    return {
        "host": source.get("CRAWLUTRON_HOST", cls.host),
        "global_concurrency": get_mapping_int(
            source,
            "CRAWLUTRON_GLOBAL_CONCURRENCY",
            # A default_factory field has no class attribute to fall back to, so
            # the derived budget is named here — the same call the factory makes.
            derived_global_concurrency(),
            lo=1,
            hi=MAX_OPERATOR_CONCURRENCY,
            validate=in_range(1, MAX_OPERATOR_CONCURRENCY),
            validate_event="operator_global_concurrency_out_of_range",
        ),
        "per_domain_concurrency": get_mapping_int(
            source, "CRAWLUTRON_PER_DOMAIN_CONCURRENCY", cls.per_domain_concurrency
        ),
        "per_domain_delay_ms": get_mapping_int(
            source, "CRAWLUTRON_PER_DOMAIN_DELAY_MS", cls.per_domain_delay_ms
        ),
        "max_batch_size": get_mapping_int(source, "CRAWLUTRON_MAX_BATCH_SIZE", cls.max_batch_size, lo=1),
        "default_timeout_seconds": get_mapping_int(
            source,
            "CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS",
            cls.default_timeout_seconds,
            # Bounded by the same declaration the policy is validated against,
            # so out-of-range is rejected loudly, never silently clamped.
            lo=1,
            hi=MAX_HTTP_TIMEOUT_SECONDS,
            validate=in_range(1, MAX_HTTP_TIMEOUT_SECONDS),
            validate_event="operator_timeout_out_of_range",
        ),
        "default_max_retries": get_mapping_int(
            source,
            "CRAWLUTRON_DEFAULT_MAX_RETRIES",
            cls.default_max_retries,
            # The deployment ceiling, not the per-job one: capped at
            # MAX_RETRIES, so an operator asking for more is told so.
            lo=0,
            hi=MAX_RETRIES,
            validate=in_range(0, MAX_RETRIES),
            validate_event="operator_max_retries_out_of_range",
        ),
    }


def _policy_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> PolicyFields:
    """Robots, host allow/deny lists, and the log sink's level and rotation."""
    return {
        "respect_robots": parse_bool_value(
            source.get("CRAWLUTRON_RESPECT_ROBOTS"),
            cls.respect_robots,
            env_name="CRAWLUTRON_RESPECT_ROBOTS",
        ),
        "allowed_hosts": source.get("CRAWLUTRON_ALLOWED_HOSTS", cls.allowed_hosts),
        "denied_hosts": source.get("CRAWLUTRON_DENIED_HOSTS", cls.denied_hosts),
        "allowed_ports": source.get("CRAWLUTRON_ALLOWED_PORTS", cls.allowed_ports),
        "denied_ports": source.get("CRAWLUTRON_DENIED_PORTS", cls.denied_ports),
        "log_level": source.get("CRAWLUTRON_LOG_LEVEL", cls.log_level),
        "log_file_path": source.get(ENVIRONMENT_FIELD_ALIASES["log_file_path"], cls.log_file_path),
        "log_file_max_bytes": get_mapping_int(
            source, ENVIRONMENT_FIELD_ALIASES["log_file_max_bytes"], cls.log_file_max_bytes
        ),
        "log_file_backup_count": get_mapping_int(
            source, ENVIRONMENT_FIELD_ALIASES["log_file_backup_count"], cls.log_file_backup_count
        ),
    }


def _persistence_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> PersistenceFields:
    """Disk caches, cookie persistence, and the adaptive-throttling triple."""
    return {
        "cache_dir": source.get("CRAWLUTRON_CACHE_DIR", cls.cache_dir),
        "cache_ttl_seconds": get_mapping_int(
            source,
            "CRAWLUTRON_CACHE_TTL_SECONDS",
            cls.cache_ttl_seconds,
            lo=0,
            hi=86_400,
        ),
        "content_cache_enabled": parse_bool_value(
            source.get("CRAWLUTRON_CONTENT_CACHE_ENABLED"),
            cls.content_cache_enabled,
            env_name="CRAWLUTRON_CONTENT_CACHE_ENABLED",
        ),
        "adaptive_throttling": parse_bool_value(
            source.get("CRAWLUTRON_ADAPTIVE_THROTTLING"),
            cls.adaptive_throttling,
            env_name="CRAWLUTRON_ADAPTIVE_THROTTLING",
        ),
        "adaptive_min_delay": get_mapping_float(
            source, "CRAWLUTRON_ADAPTIVE_MIN_DELAY", cls.adaptive_min_delay
        ),
        "adaptive_max_delay": get_mapping_float(
            source, "CRAWLUTRON_ADAPTIVE_MAX_DELAY", cls.adaptive_max_delay
        ),
        "adaptive_latency_factor": get_mapping_float(
            source, "CRAWLUTRON_ADAPTIVE_LATENCY_FACTOR", cls.adaptive_latency_factor
        ),
        "cookie_persistence_enabled": parse_bool_value(
            source.get("CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED"),
            cls.cookie_persistence_enabled,
            env_name="CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED",
        ),
        "cookie_jar_path": source.get("CRAWLUTRON_COOKIE_JAR_PATH", cls.cookie_jar_path),
    }


def _transport_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> TransportFields:
    """HTTP connection-pool sizing and keepalive expiry."""
    # <= 0 bricks the httpx client at first fetch; 512 is the pool cap the
    # README and .env.example document (the admission concurrency ceiling).
    http_max_connections = get_mapping_int(
        source,
        "CRAWLUTRON_HTTP_MAX_CONNECTIONS",
        default_http_max_connections(),
        lo=1,
        hi=512,
        validate=in_range(1, 512),
        validate_event="http_max_connections_out_of_range",
    )
    # httpx documents keepalive <= connections; refusal logs above the ceiling.
    # A negative floor clamps to 0 like cache_ttl; only ceilings refuse loudly.
    http_max_keepalive = get_mapping_int(
        source,
        "CRAWLUTRON_HTTP_MAX_KEEPALIVE",
        default_http_keepalive(),
        lo=0,
        hi=http_max_connections,
        validate=in_range(0, http_max_connections),
        validate_event="http_max_keepalive_above_max_connections",
    )
    # A negative idle expiry is meaningless: the floor clamps to 0.0 like
    # the sibling adaptive-timeout knobs; only ceilings refuse loudly.
    http_keepalive_expiry = get_mapping_float(
        source, "CRAWLUTRON_HTTP_KEEPALIVE_EXPIRY", cls.http_keepalive_expiry, lo=0.0
    )
    return {
        "http_max_connections": http_max_connections,
        "http_max_keepalive": http_max_keepalive,
        "http_keepalive_expiry": http_keepalive_expiry,
    }


def _browser_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> BrowserFields:
    """Browser render caps, challenge wait, and the fixed-overhead render knobs."""
    _cw_lo, _cw_hi = CrawlPolicyLimits.challenge_wait_bounds()
    return {
        "max_browser_renders": get_mapping_int(
            source, "CRAWLUTRON_MAX_BROWSER_RENDERS", cls.max_browser_renders
        ),
        "max_concurrent_pages": get_mapping_int(
            source, "CRAWLUTRON_MAX_CONCURRENT_PAGES", cls.max_concurrent_pages
        ),
        # CrawlPolicyLimits bounds challenge_wait_seconds at [ge, le] (default
        # 15); the settings read derives its bound from that model's metadata.
        "challenge_wait_seconds": get_mapping_int(
            source,
            "CRAWLUTRON_CHALLENGE_WAIT_SECONDS",
            cls.challenge_wait_seconds,
            lo=_cw_lo,
            hi=_cw_hi,
            validate=in_range(_cw_lo, _cw_hi),
            validate_event="challenge_wait_seconds_out_of_range",
        ),
        "browser_lazy_scroll_steps": get_mapping_int(
            source,
            ENVIRONMENT_FIELD_ALIASES["browser_lazy_scroll_steps"],
            cls.browser_lazy_scroll_steps,
            lo=0,
        ),
        "browser_lazy_scroll_delay_seconds": get_mapping_float(
            source,
            ENVIRONMENT_FIELD_ALIASES["browser_lazy_scroll_delay_seconds"],
            cls.browser_lazy_scroll_delay_seconds,
            lo=0.0,
        ),
        "browser_cookie_harvest_timeout_seconds": get_mapping_float(
            source,
            ENVIRONMENT_FIELD_ALIASES["browser_cookie_harvest_timeout_seconds"],
            cls.browser_cookie_harvest_timeout_seconds,
            lo=0.0,
        ),
    }


def _extraction_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> ExtractionFields:
    """Extraction deadlines and the markdown size cap."""
    return {
        "extraction_doc_timeout": get_mapping_float(
            source, "CRAWLUTRON_EXTRACTION_DOC_TIMEOUT", cls.extraction_doc_timeout, lo=0.0
        ),
        "extraction_selector_timeout": get_mapping_float(
            source,
            "CRAWLUTRON_EXTRACTION_SELECTOR_TIMEOUT",
            cls.extraction_selector_timeout,
            lo=0.0,
        ),
        "extraction_doc_acquire_timeout": get_mapping_float(
            source,
            "CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT",
            cls.extraction_doc_acquire_timeout,
            lo=0.0,
        ),
        "extraction_max_markdown": get_mapping_int(
            source, "CRAWLUTRON_EXTRACTION_MAX_MARKDOWN", cls.extraction_max_markdown, lo=1
        ),
    }


def _search_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> SearchFields:
    """Search provider selection, API keys, result limits, and key admin."""
    return {
        "search_provider": source.get("CRAWLUTRON_SEARCH_PROVIDER", cls.search_provider),
        "tavily_api_key": source.get("CRAWLUTRON_TAVILY_API_KEY", cls.tavily_api_key),
        "brave_api_key": source.get("CRAWLUTRON_BRAVE_API_KEY", cls.brave_api_key),
        "serper_api_key": source.get("CRAWLUTRON_SERPER_API_KEY", cls.serper_api_key),
        "search_limit_default": get_mapping_int(
            source, "CRAWLUTRON_SEARCH_LIMIT_DEFAULT", cls.search_limit_default
        ),
        "search_limit_max": get_mapping_int(source, "CRAWLUTRON_SEARCH_LIMIT_MAX", cls.search_limit_max),
        "search_timeout_seconds": get_mapping_int(
            source, "CRAWLUTRON_SEARCH_TIMEOUT_SECONDS", cls.search_timeout_seconds
        ),
        "key_admin_token": source.get("CRAWLUTRON_KEY_ADMIN_TOKEN", cls.key_admin_token),
        "webhook_secret": source.get("CRAWLUTRON_WEBHOOK_SECRET", cls.webhook_secret),
        "max_watches_per_caller": get_mapping_int(
            source, "CRAWLUTRON_MAX_WATCHES_PER_CALLER", cls.max_watches_per_caller, lo=1
        ),
    }


def _retention_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> RetentionFields:
    """Retention sweep grace: tombstones are reclaimed this many seconds after deletion.

    Reads ``CRAWLUTRON_RETENTION_SWEEP_GRACE_SECONDS``; out-of-range is refused
    with ``operator_retention_grace_out_of_range``, never silently clamped.
    """
    return {
        "retention_sweep_grace_seconds": get_mapping_int(
            source,
            "CRAWLUTRON_RETENTION_SWEEP_GRACE_SECONDS",
            cls.retention_sweep_grace_seconds,
            lo=0,
            hi=MAX_TOMBSTONE_GRACE_SECONDS,
            validate=in_range(0, MAX_TOMBSTONE_GRACE_SECONDS),
            validate_event="operator_retention_grace_out_of_range",
        ),
    }


def _parse_egress_proxy_url(raw: str) -> str:
    """Validate the operator egress proxy endpoint: refuse userinfo, query/fragment,
    unsupported scheme, missing host, invalid port. Private container hosts allowed."""
    if not raw:
        return ""
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported egress proxy scheme: {parts.scheme!r}")
    if parts.username or parts.password:
        raise ValueError("egress proxy must not include userinfo")
    if parts.query or parts.fragment:
        raise ValueError("egress proxy must not include query or fragment")
    if parts.path and parts.path != "/":
        raise ValueError("egress proxy must not include a path")
    if not parts.hostname:
        raise ValueError("egress proxy must include a host")
    if parts.port is not None and (parts.port < 1 or parts.port > 65535):
        raise ValueError(f"invalid egress proxy port: {parts.port}")
    return raw


def _ops_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> OpsFields:
    """The webhook cap, user agent, headless switch, and warmup URL list."""
    raw_warmup = source.get("CRAWLUTRON_WARMUP_URLS", "")
    return {
        "max_webhook_size": get_mapping_int(
            source, "CRAWLUTRON_MAX_WEBHOOK_SIZE", cls.max_webhook_size, lo=1
        ),
        "user_agent": source.get("CRAWLUTRON_USER_AGENT", cls.user_agent).strip(),
        "headless": parse_bool_value(
            source.get("CRAWLUTRON_HEADLESS"),
            cls.headless,
            env_name="CRAWLUTRON_HEADLESS",
        ),
        "warmup_urls": tuple(u.strip() for u in raw_warmup.split(",") if u.strip()),
        "egress_proxy_url": _parse_egress_proxy_url(
            source.get("CRAWLUTRON_EGRESS_PROXY_URL", cls.egress_proxy_url)
        ),
    }
