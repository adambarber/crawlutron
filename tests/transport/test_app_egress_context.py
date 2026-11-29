"""The application owns its deployment host and env vocabulary."""

from __future__ import annotations

import pytest

from safe_url import configure_egress_context, default_egress_context, host_egress_reason
from safe_url.host_policy import allow_private_targets, reset_private_target_memo


@pytest.fixture(autouse=True)
def _restore_context():
    previous = default_egress_context()
    reset_private_target_memo()
    yield
    configure_egress_context(previous)
    reset_private_target_memo()


def test_importing_crawlutron_configures_app_egress_context():
    context = default_egress_context()
    assert context.private_target_env == "CRAWLUTRON_ALLOW_PRIVATE_TARGETS"
    assert "host.docker.internal" in context.private_hosts
    assert "localhost" in context.private_hosts


def test_app_context_refuses_app_private_host(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")
    reset_private_target_memo()
    assert host_egress_reason("host.docker.internal") == "private_network_target"


def test_app_env_name_unlocks_private_targets(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")
    reset_private_target_memo()
    assert allow_private_targets() is True


def test_app_reader_uses_the_declared_env_name(monkeypatch):
    from safe_url import HostPolicy
    from safe_url.normalized_url import NormalizedUrl

    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")
    reset_private_target_memo()
    raw = NormalizedUrl("http://localhost/x", policy=HostPolicy.unrestricted()).raw
    assert raw == "http://localhost/x"
