"""Shared deployment-audit fixture cases for the core and CLI test modules."""

from __future__ import annotations

AUDIT_ENV_TO_CLEAR = (
    "CRAWLUTRON_POLICY_FILE",
    "CRAWLUTRON_ALLOW_PRIVATE_TARGETS",
    "CRAWLUTRON_TAVILY_API_KEY",
    "CRAWLUTRON_WEBHOOK_SECRET",
    "CRAWLUTRON_WARMUP_URLS",
    "CRAWLUTRON_EGRESS_PROXY_URL",
    "CRAWLUTRON_ALLOWED_HOSTS",
    "CRAWLUTRON_DENIED_HOSTS",
    "CRAWLUTRON_ALLOWED_PORTS",
    "CRAWLUTRON_DENIED_PORTS",
    "CRAWLUTRON_RESPECT_ROBOTS",
    "CRAWLUTRON_SEARCH_PROVIDER",
    "CRAWLUTRON_HEADLESS",
)

MALFORMED_PORT_KNOBS = ("CRAWLUTRON_ALLOWED_PORTS", "CRAWLUTRON_DENIED_PORTS")

INVALID_SECRET_CASES = (
    ("CRAWLUTRON_SEARCH_PROVIDER", "sk-live-SECRET-ggg"),
    ("CRAWLUTRON_HEADLESS", "mayde-SECRET-ccc"),
    ("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "sk-live-SECRET-hhh"),
)


def clean_audit_env(monkeypatch) -> None:
    """Remove every deployment-audit knob a test may have inherited."""
    for name in AUDIT_ENV_TO_CLEAR:
        monkeypatch.delenv(name, raising=False)
