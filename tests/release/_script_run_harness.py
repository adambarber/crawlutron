"""Shared arrangement for release scripts wired to a FakeRun and a scratch root."""

from __future__ import annotations

from tests.release._fake_run import FakeRun


def wire_script(monkeypatch, module, tmp_path, *, fake=None, envs=None):
    """Point ``module`` at a scratch root and a recording runner, then set ``envs``."""
    run = fake if fake is not None else FakeRun()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "_run", run)
    for name, value in (envs or {}).items():
        monkeypatch.setenv(name, value)
    return run
