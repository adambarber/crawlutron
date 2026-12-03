"""Tests for the release-script subprocess environment harness."""

from __future__ import annotations

import os

import pytest

from tests.release._test_base import _child_env


def test_ambient_variables_never_reach_a_release_script(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the declared baseline is inherited, so host CI state cannot steer a script."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("CI", "true")
    env = _child_env({"NATIVE_VERSION": "0.5.2"})
    assert "GITHUB_EVENT_NAME" not in env
    assert "CI" not in env
    assert env["NATIVE_VERSION"] == "0.5.2"


def test_the_declared_baseline_is_present_when_the_host_has_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PATH and HOME survive because the scripts spawn git, uv, docker, and gh."""
    # Declare HOME rather than inheriting it: the baseline is hermetic, so this
    # asserts propagation and holds on a host (or sandbox) that has no HOME.
    monkeypatch.setenv("HOME", "/home/declared")
    env = _child_env({})
    inherited = [key for key in ("PATH", "HOME") if key in os.environ]
    assert inherited, "the host provides no baseline key at all, so nothing was exercised"
    for key in inherited:
        assert env[key] == os.environ[key]
