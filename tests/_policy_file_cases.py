"""Shared policy-file fixture text and writer for the policy-file tests."""

from __future__ import annotations

from pathlib import Path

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
