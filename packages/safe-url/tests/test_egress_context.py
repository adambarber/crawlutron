"""Host and env vocabulary is injected; the library keeps no deployment literals."""

from __future__ import annotations

import logging

import pytest

from safe_url import (
    EgressContext,
    configure_egress_context,
    default_egress_context,
    host_egress_reason,
)
from safe_url.host_policy import allow_private_targets, reset_private_target_memo
from tests._walk_primitives import discovered_files
from utils.paths import SAFE_URL_ROOT


@pytest.fixture(autouse=True)
def _generic_context():
    previous = default_egress_context()
    configure_egress_context(EgressContext())
    reset_private_target_memo()
    yield
    configure_egress_context(previous)
    reset_private_target_memo()


def test_library_default_carries_no_app_host_or_env_name():
    context = EgressContext()
    assert context.private_hosts == ("localhost",)
    assert context.private_target_env == "SAFE_URL_ALLOW_PRIVATE_TARGETS"


def test_app_host_is_public_without_injection():
    assert host_egress_reason("host.docker.internal") is None


def test_injected_private_host_is_refused():
    context = EgressContext(private_hosts=("host.docker.internal",))
    assert host_egress_reason("host.docker.internal", context=context) == "private_network_target"


def test_injected_env_name_is_the_only_one_honored(monkeypatch):
    context = EgressContext(private_target_env="SAFE_URL_TEST_ALLOW_PRIVATE")
    monkeypatch.setenv("SAFE_URL_TEST_ALLOW_PRIVATE", "1")
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")
    reset_private_target_memo()
    assert allow_private_targets(context=context) is True


def test_injected_decision_overrides_the_generic_env_path(monkeypatch):
    context = EgressContext(
        private_target_env="SAFE_URL_TEST_DECISION",
        private_target_decision=lambda: True,
    )
    monkeypatch.setenv("SAFE_URL_TEST_DECISION", "0")
    reset_private_target_memo()
    assert allow_private_targets(context=context) is True


def test_library_source_has_no_deployment_vocabulary():
    sources = discovered_files(SAFE_URL_ROOT, "*.py", include_content=True)
    assert len(sources) >= 8
    for path, text in sources.items():
        assert "CRAWLUTRON_" not in text, path
        assert "host.docker.internal" not in text, path


def test_invalid_env_warning_names_the_injected_env(monkeypatch, caplog):
    context = EgressContext(private_target_env="SAFE_URL_TEST_PRIVATE")
    monkeypatch.setenv("SAFE_URL_TEST_PRIVATE", "2")
    reset_private_target_memo()
    caplog.set_level(logging.WARNING, logger="safe_url.host_policy")
    assert allow_private_targets(context=context) is False
    assert any(
        "invalid_bool_env for SAFE_URL_TEST_PRIVATE" in record.getMessage() for record in caplog.records
    )
