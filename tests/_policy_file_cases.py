"""Shared policy-file fixture text and writer for the policy-file tests."""

from __future__ import annotations

from pathlib import Path

from crawlutron.config.settings import CrawlerSettings

INVALID_UTF8_PATHS = (
    "\udcff",
    "\udcff/policy\udcff.toml",
    "  \udcff  ",
    "  \udcff/policy\udcff.toml  ",
)
INVALID_UTF8_IDS = ("bare-surrogate", "path-surrogate", "padded-bare", "padded-path")

VALID_POLICY = """schema_version = "2026-06-23"

[hosts]
allowed = ["file.example", "sub.example.org"]
denied = ["denied.example"]

[ports]
allowed = [80, 443, 8443]
denied = [6379]

[robots]
respect = false

[limits]
timeout_seconds = 12
max_retries = 2
"""


def write_policy(tmp_path: Path, text: str = VALID_POLICY, name: str = "policy.toml") -> Path:
    """Write one policy file under the test's tmp_path and return its path."""
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def use_policy(monkeypatch, tmp_path: Path, text: str = VALID_POLICY, name: str = "policy.toml") -> Path:
    """Write a policy file and point CRAWLUTRON_POLICY_FILE at it for this test."""
    path = write_policy(tmp_path, text, name)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    return path


def settings_for(tmp_path: Path, **env: str) -> CrawlerSettings:
    """Explicit settings rooted in tmp_path, with optional CRAWLUTRON_* overrides."""
    mapping = {
        "CRAWLUTRON_CACHE_DIR": str(tmp_path / "cache"),
        "CRAWLUTRON_LOG_FILE": str(tmp_path / "logs" / "crawlutron.jsonl"),
    }
    mapping.update({f"CRAWLUTRON_{key.upper()}": value for key, value in env.items()})
    return CrawlerSettings.from_mapping(mapping)
