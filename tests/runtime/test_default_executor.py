"""The loop's default executor is sized once at startup (#360)."""

import asyncio
import concurrent.futures
import logging

import pytest

from crawlutron.runtime.pressure_sizing import default_executor_workers


def test_default_executor_workers_is_derived_and_capped():
    """The bound derives from the box (never below 8, capped at 32) and honors
    an operator override, mirroring doc_worker_count's derivation pattern."""
    workers = default_executor_workers()
    assert 8 <= workers <= 32


def test_the_executor_override_env_is_gone(monkeypatch):
    """The pool is engine sizing: the retired override changes nothing.

    Kills the mutant that re-reads CRAWLUTRON_DEFAULT_EXECUTOR_WORKERS: 12
    would then leak through on any box whose derivation differs from 12.
    """
    from crawlutron.runtime import pressure_sizing

    # Two cores derive the floor of 8 -- an independent value from the 12 the
    # retired env key would inject, so the row bites on any host.
    monkeypatch.setattr(pressure_sizing, "available_cpus", lambda: 2.0)
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_EXECUTOR_WORKERS", "12")
    assert default_executor_workers() == 8


async def test_lifespan_installs_a_sized_default_executor(caplog):
    """Startup sizes the shared asyncio.to_thread pool: a bare loop has no
    default executor installed, so this is red until the lifespan sets one."""
    from crawlutron_rest.main import install_default_executor

    loop = asyncio.get_running_loop()
    # _default_executor is the asyncio-internal slot the lifespan installs
    # through; the reads name that slot, not the public setter.
    executor_slot = getattr(loop, "_default_executor", None)
    try:
        with caplog.at_level(logging.WARNING):
            install_default_executor(loop)
        executor_slot = getattr(loop, "_default_executor", None)
        assert isinstance(executor_slot, concurrent.futures.ThreadPoolExecutor)
        assert executor_slot._max_workers == default_executor_workers()
        # The quiet half: a successful install must not warn, or the failure
        # warning below would fire on every boot and stop meaning anything.
        assert "default_executor_install_failed" not in caplog.text
    finally:
        executor_slot = getattr(loop, "_default_executor", None)
        if executor_slot is not None:
            # The private slot reset is the teardown seam the lifespan owns;
            # object.__setattr__ names it (the doubles' seam spelling).
            object.__setattr__(loop, "_default_executor", None)
            executor_slot.shutdown(wait=False, cancel_futures=True)


@pytest.mark.parametrize("bad", [AttributeError, RuntimeError])
async def test_lifespan_executor_failure_is_survivable(monkeypatch, caplog, bad):
    """A sizing failure must not take down startup: the loop falls back to
    Python's implicit default rather than refusing to start."""
    from crawlutron_rest import main as app_main

    loop = asyncio.get_running_loop()
    before = getattr(loop, "_default_executor", None)
    monkeypatch.setattr(app_main, "default_executor_workers", lambda: (_ for _ in ()).throw(bad()))
    with caplog.at_level(logging.WARNING):
        app_main.install_default_executor(loop)
    # The loop kept exactly what it had: nothing was half-installed, so the
    # fallback really is Python's implicit default and not a broken slot.
    assert getattr(loop, "_default_executor", None) is before
    # Distinguish "survived and said why" from "never ran": the named warning
    # is the only signal an operator has that sizing degraded.
    assert "default_executor_install_failed" in caplog.text
