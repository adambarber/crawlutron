"""The environment knobs a production reader consumes, rendered by a scripts walk.

Never hand-edited: the drift gate re-renders and compares; repair it with
``.venv/bin/python -m scripts.env_knob_walk --render`` (#2275).
"""

from __future__ import annotations

#: The drift gate quotes this text when the committed render is stale (#2275).
DRIFT_VERDICT = "committed manifest differs from the generated reader walk"

#: The one prefix every knob shares: the census and the render agree by construction.
ENV_KEY_PREFIX = "CRAWLUTRON_"

#: Every ``CRAWLUTRON_*`` name a production reader passes to an environment door.
RECOGNIZED_ENV_NAMES: frozenset[str] = frozenset(
    {
        "CRAWLUTRON_ADAPTIVE_THROTTLING",
        "CRAWLUTRON_ALLOWED_HOSTS",
        "CRAWLUTRON_ALLOWED_PORTS",
        "CRAWLUTRON_ALLOW_PRIVATE_TARGETS",
        "CRAWLUTRON_API_KEY",
        "CRAWLUTRON_BASE_URL",
        "CRAWLUTRON_BRAVE_API_KEY",
        "CRAWLUTRON_BROWSER_ARCH",
        "CRAWLUTRON_CACHE_DIR",
        "CRAWLUTRON_CACHE_TTL_SECONDS",
        "CRAWLUTRON_CHALLENGE_WAIT_SECONDS",
        "CRAWLUTRON_CONTENT_CACHE_ENABLED",
        "CRAWLUTRON_CONTENT_RAM_BUDGET_BYTES",
        "CRAWLUTRON_COOKIE_ENCRYPTION_KEY",
        "CRAWLUTRON_COOKIE_HARVEST_TIMEOUT_SECONDS",
        "CRAWLUTRON_COOKIE_JAR_PATH",
        "CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED",
        "CRAWLUTRON_DEFAULT_MAX_RETRIES",
        "CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS",
        "CRAWLUTRON_DENIED_HOSTS",
        "CRAWLUTRON_DENIED_PORTS",
        "CRAWLUTRON_EGRESS_PROXY_URL",
        "CRAWLUTRON_EXTRACTION_DOC_WORKERS",
        "CRAWLUTRON_GLOBAL_CONCURRENCY",
        "CRAWLUTRON_HEADLESS",
        "CRAWLUTRON_HOST",
        "CRAWLUTRON_KEY_ADMIN_TOKEN",
        "CRAWLUTRON_LAZY_SCROLL_DELAY_SECONDS",
        "CRAWLUTRON_LAZY_SCROLL_STEPS",
        "CRAWLUTRON_LOG_FILE",
        "CRAWLUTRON_LOG_LEVEL",
        "CRAWLUTRON_MAX_ACTIVE_REQUESTS",
        "CRAWLUTRON_MAX_BATCH_SIZE",
        "CRAWLUTRON_MAX_CONCURRENT_PAGES",
        "CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY",
        "CRAWLUTRON_PER_DOMAIN_CONCURRENCY",
        "CRAWLUTRON_PER_DOMAIN_DELAY_MS",
        "CRAWLUTRON_POLICY_FILE",
        "CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID",
        "CRAWLUTRON_RECEIPT_HMAC_KEYRING",
        "CRAWLUTRON_RESPECT_ROBOTS",
        "CRAWLUTRON_RESULT_MAX_ENTRIES",
        "CRAWLUTRON_RESULT_TTL_SECONDS",
        "CRAWLUTRON_RETENTION_SECONDS",
        "CRAWLUTRON_SEARCH_PROVIDER",
        "CRAWLUTRON_SERPER_API_KEY",
        "CRAWLUTRON_TAVILY_API_KEY",
        "CRAWLUTRON_TRUSTED_PROXY_HOPS",
        "CRAWLUTRON_USER_AGENT",
        "CRAWLUTRON_WARMUP_URLS",
        "CRAWLUTRON_WEBHOOK_SECRET",
        "CRAWLUTRON_WORKERS",
    }
)
