"""Typed return shapes for the settings field readers.

Declared here so ``settings.py`` stays under the file ceiling; each reader
consumes the conventional ``CRAWLUTRON_<FIELD>`` name with no alias table.
"""

from __future__ import annotations

from typing import TypedDict


class CoreFields(TypedDict):
    """The keys `_core_fields` reads; the constructor consumes them by name."""

    host: str
    global_concurrency: int
    per_domain_concurrency: int
    per_domain_delay_ms: int
    max_batch_size: int
    default_timeout_seconds: int
    default_max_retries: int


class PolicyFields(TypedDict):
    """The keys `_policy_fields` reads: robots, hosts, ports, and the log sink."""

    respect_robots: bool
    allowed_hosts: str
    denied_hosts: str
    allowed_ports: str
    denied_ports: str
    log_level: str
    log_file: str


class PersistenceFields(TypedDict):
    """The keys `_persistence_fields` reads: caches and adaptive throttling."""

    cache_dir: str
    cache_ttl_seconds: int
    content_cache_enabled: bool
    adaptive_throttling: bool
    cookie_persistence_enabled: bool
    cookie_jar_path: str
    cookie_encryption_key: str


class BrowserFields(TypedDict):
    """The keys `_browser_fields` reads: render caps and fixed overheads."""

    max_concurrent_pages: int
    challenge_wait_seconds: int
    lazy_scroll_steps: int
    lazy_scroll_delay_seconds: float
    cookie_harvest_timeout_seconds: float


class SearchFields(TypedDict):
    """The keys `_search_fields` reads: search providers and key admin."""

    search_provider: str
    tavily_api_key: str
    brave_api_key: str
    serper_api_key: str
    key_admin_token: str
    webhook_secret: str


class RetentionFields(TypedDict):
    """The keys `retention_fields` reads: the one retention promise."""

    retention_seconds: int


class ReceiptFields(TypedDict):
    """The keys `read_receipt_fields` reads: the dedicated receipt keyring pair."""

    receipt_hmac_keyring: str
    receipt_active_key_id: str


class OpsFields(TypedDict):
    """The keys `_ops_fields` reads: the formerly-direct operator knobs."""

    user_agent: str
    headless: bool
    warmup_urls: tuple[str, ...]
    egress_proxy_url: str
