from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, fields
from functools import cached_property
from urllib.parse import urlsplit

from crawlutron.config.env import (
    get_mapping_float,
    get_mapping_int,
    in_range,
    parse_bool_value,
)
from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.env_reader_keys import ENV_KEY_PREFIX, RECOGNIZED_ENV_NAMES
from crawlutron.config.receipt_keyring import (
    ReceiptKeyring,
    parse_receipt_keyring,
)
from crawlutron.config.settings_diagnostics import warning
from crawlutron.config.settings_retention import retention_fields
from crawlutron.config.settings_shapes import (
    BrowserFields,
    CoreFields,
    OpsFields,
    PersistenceFields,
    PolicyFields,
    ReceiptFields,
    SearchFields,
)
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.runtime.pressure_sizing import (
    derived_global_concurrency,
)
from crawlutron.runtime.resource_budget import MAX_OPERATOR_CONCURRENCY
from crawlutron.vocabulary.limits import (
    DEFAULT_CHALLENGE_WAIT_SECONDS,
    DEFAULT_COOKIE_HARVEST_TIMEOUT_SECONDS,
    DEFAULT_LAZY_SCROLL_DELAY_SECONDS,
    DEFAULT_LAZY_SCROLL_STEPS,
    DEFAULT_MAX_CONCURRENT_PAGES,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETENTION_SECONDS,
    MAX_HTTP_TIMEOUT_SECONDS,
    MAX_RETRIES,
)
from crawlutron.vocabulary.log_levels import HONOURED_LOG_LEVELS
from crawlutron.vocabulary.search_providers import SELECTABLE_PROVIDERS
from safe_url.url_redaction import redacted_marker

#: The one prefix every knob shares: the environment census and the reader render agree by it.
_KEY_PREFIX = ENV_KEY_PREFIX


def recognized_setting_keys() -> set[str]:
    """Every conventional environment name a production reader consumes.

    The set is the committed render of ``scripts.env_knob_walk``, never the field roster:
    a knob an operator sets but no reader consumes would otherwise look recognized.
    """
    return set(RECOGNIZED_ENV_NAMES)


@dataclass(frozen=True)
class CrawlerSettings:
    # Loopback by default: the service has no caller authentication, and a
    # container deployment must set 0.0.0.0 explicitly (compose does, gated).
    host: str = "127.0.0.1"
    # Per-crawl budget derived from this box's RAM capacity (floor 1), so a
    # big host is not throttled to a small one's width.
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
    log_file: str = "./logs/crawlutron.jsonl"
    cache_dir: str = "./cache"
    cache_ttl_seconds: int = 3600
    # Opt-in disk content cache. Disabled by default so per-URL content is
    # always freshly fetched unless explicitly enabled (e.g. in the container image).
    content_cache_enabled: bool = False
    # Adaptive throttling: per-domain delay is driven by observed latency.
    adaptive_throttling: bool = True
    cookie_persistence_enabled: bool = False
    cookie_jar_path: str = "./cache/cookie_jar.json"
    # Maximum concurrent browser pages in this process (pinned default 3);
    # admission also derives browser capacity from measured memory and CPU.
    max_concurrent_pages: int = DEFAULT_MAX_CONCURRENT_PAGES
    challenge_wait_seconds: int = DEFAULT_CHALLENGE_WAIT_SECONDS
    # Browser fixed-overhead knobs (defaults equal the built-in behavior); the
    # per-request browser_profile keys override them per render.
    lazy_scroll_steps: int = DEFAULT_LAZY_SCROLL_STEPS
    lazy_scroll_delay_seconds: float = DEFAULT_LAZY_SCROLL_DELAY_SECONDS
    cookie_harvest_timeout_seconds: float = DEFAULT_COOKIE_HARVEST_TIMEOUT_SECONDS
    # Search provider configuration (POST /v1/search): "auto" picks the first
    # configured keyed provider, falling back to keyless DuckDuckGo HTML.
    search_provider: str = "auto"
    tavily_api_key: str = field(repr=False, default="")
    brave_api_key: str = field(repr=False, default="")
    serper_api_key: str = field(repr=False, default="")
    # Operator token gating /v1/keys issuance, listing, and revocation. Empty
    # disables the HTTP surface for key management (no token, no minting).
    key_admin_token: str = field(repr=False, default="")
    # Shared HMAC key for outbound webhook signatures; empty disables signing.
    webhook_secret: str = field(repr=False, default="")
    # Dedicated receipt HMAC keyring JSON and its active key id; a blank pair disables signing.
    receipt_hmac_keyring: str = field(repr=False, default="")
    receipt_active_key_id: str = ""
    # Cookie-at-rest encryption key; empty refuses to persist cookie state
    # rather than storing it verbatim (plaintext session replay is a breach).
    cookie_encryption_key: str = field(repr=False, default="")
    # One retention window: tombstones are reclaimed and terminal rows pruned
    # after this age. 86400s (24h) is our stated retention promise.
    retention_seconds: int = DEFAULT_RETENTION_SECONDS
    # Browser operator knobs: user_agent (empty = engine default), headless,
    # and warmup_urls (comma-separated startup warm targets).
    user_agent: str = ""
    headless: bool = True
    warmup_urls: tuple[str, ...] = ()
    # Operator-configured egress proxy endpoint. Empty → in-process loopback
    # listener; configured → use that sidecar and do not start a listener.
    egress_proxy_url: str = ""

    # Parsed receipt keyring, validated once at construction and cached.
    @cached_property
    def receipt_keyring(self) -> ReceiptKeyring:
        return parse_receipt_keyring(self.receipt_hmac_keyring, self.receipt_active_key_id)

    def __post_init__(self) -> None:
        # Parse and cache the keyring once at construction when both knobs are
        # configured; otherwise parsing defers to the cached property.
        if self.receipt_hmac_keyring and self.receipt_active_key_id:
            _ = self.receipt_keyring

    @classmethod
    def from_mapping(cls, values: Mapping[str, str] | None = None) -> CrawlerSettings:
        """Build settings from a mapping (os.environ by default); explicit mapping refuses unknown keys."""
        source = os.environ if values is None else values
        if values is None:
            warn_unknown_env_names()
        else:
            refused = sorted(set(values) - recognized_setting_keys())
            if refused:
                raise ValueError("unknown setting keys: " + ", ".join(refused))
            _warn_unmapped_mapping_keys(values)
        return cls(
            **_core_fields(cls, source),
            **_policy_fields(cls, source),
            **_persistence_fields(cls, source),
            **_browser_fields(cls, source),
            **_search_fields(cls, source),
            **retention_fields(cls, source),
            **read_receipt_fields(cls, source),
            **_ops_fields(cls, source),
        )


def read_receipt_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> ReceiptFields:
    """Read the dedicated receipt keyring env pair from a mapping."""
    del cls
    return {
        "receipt_hmac_keyring": source.get("CRAWLUTRON_RECEIPT_HMAC_KEYRING", ""),
        "receipt_active_key_id": source.get("CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID", ""),
    }


def _warn_unmapped_mapping_keys(values: Mapping[str, str]) -> None:
    """Warn for a recognized name this mapping carries that no settings field can land on.

    ``CRAWLUTRON_WORKERS`` is read from the mapping by its own module, so a caller passing
    one here supplies a value no field will hold: report it, never refuse a reader knob.
    """
    unmapped = sorted(set(values) - _field_keys())
    for name in unmapped:
        warning(
            __name__,
            "unmapped_env_key for %s: a reader consumes it, but no settings field lands it",
            name,
            extra={"env_name": name},
        )


def setting_field_keys() -> set[str]:
    """Public door onto the conventional ``CRAWLUTRON_<FIELD>`` names a field can land on."""
    return _field_keys()


def _field_keys() -> set[str]:
    """Every ``CRAWLUTRON_<FIELD>`` name a settings field can land on."""
    return {f"{_KEY_PREFIX}{item.name.upper()}" for item in fields(CrawlerSettings)}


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
    """Robots, host allow/deny lists, and the log sink's level and path."""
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
        "log_level": _setting_choice(source, "CRAWLUTRON_LOG_LEVEL", HONOURED_LOG_LEVELS, cls.log_level),
        "log_file": source.get("CRAWLUTRON_LOG_FILE", cls.log_file),
    }


def _persistence_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> PersistenceFields:
    """Disk caches, cookie persistence, and the adaptive-throttling switch."""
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
        "cookie_persistence_enabled": parse_bool_value(
            source.get("CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED"),
            cls.cookie_persistence_enabled,
            env_name="CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED",
        ),
        "cookie_jar_path": source.get("CRAWLUTRON_COOKIE_JAR_PATH", cls.cookie_jar_path),
        "cookie_encryption_key": source.get("CRAWLUTRON_COOKIE_ENCRYPTION_KEY", cls.cookie_encryption_key),
    }


def _browser_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> BrowserFields:
    """Browser render caps, challenge wait, and the fixed-overhead render knobs."""
    _cw_lo, _cw_hi = CrawlPolicyLimits.challenge_wait_bounds()
    return {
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
        "lazy_scroll_steps": get_mapping_int(
            source, "CRAWLUTRON_LAZY_SCROLL_STEPS", cls.lazy_scroll_steps, lo=0
        ),
        "lazy_scroll_delay_seconds": get_mapping_float(
            source, "CRAWLUTRON_LAZY_SCROLL_DELAY_SECONDS", cls.lazy_scroll_delay_seconds, lo=0.0
        ),
        "cookie_harvest_timeout_seconds": get_mapping_float(
            source, "CRAWLUTRON_COOKIE_HARVEST_TIMEOUT_SECONDS", cls.cookie_harvest_timeout_seconds, lo=0.0
        ),
    }


def _search_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> SearchFields:
    """Search provider selection, API keys, and key admin."""
    return {
        "search_provider": _setting_choice(
            source, "CRAWLUTRON_SEARCH_PROVIDER", SELECTABLE_PROVIDERS, cls.search_provider
        ),
        "tavily_api_key": source.get("CRAWLUTRON_TAVILY_API_KEY", cls.tavily_api_key),
        "brave_api_key": source.get("CRAWLUTRON_BRAVE_API_KEY", cls.brave_api_key),
        "serper_api_key": source.get("CRAWLUTRON_SERPER_API_KEY", cls.serper_api_key),
        "key_admin_token": source.get("CRAWLUTRON_KEY_ADMIN_TOKEN", cls.key_admin_token),
        "webhook_secret": source.get("CRAWLUTRON_WEBHOOK_SECRET", cls.webhook_secret),
    }


def _setting_choice(source: Mapping[str, str], key: str, accepted: Iterable[str], default: str) -> str:
    """A closed-set knob: an out-of-set value warns, naming the key and the accepted set.

    Modelled on ``_parse_egress_proxy_url``, but never raising: the value falls back to the
    documented default so a typo cannot surface only as a 503 on the first search (#2275).
    """
    names = tuple(accepted)
    raw = source.get(key)
    if raw is None:
        return default
    chosen = raw.strip().lower()
    if chosen in names:
        return chosen
    warning(
        __name__,
        "invalid_setting_choice for %s: not one of %s (using %r)",
        key,
        ", ".join(names),
        default,
        extra={"env_name": key, "env_value": redacted_marker(), "fallback": default},
    )
    return default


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
    """The user agent, headless switch, and warmup URL list."""
    raw_warmup = source.get("CRAWLUTRON_WARMUP_URLS", "")
    return {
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
