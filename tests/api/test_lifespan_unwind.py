"""Red-first tests: lifespan unwinds on startup failure, runs shutdown on an
exception into the body, and tolerates partially-initialized state.
"""

from __future__ import annotations

import pytest

from tests._app_factory import fresh_app


def _install_teardown_tracking(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Track each teardown close, routing the stub through the sanctioned chokepoint.

    All reached names are public; no private app name is touched.
    """
    from crawlutron.orchestration import engine as engine_mod
    from crawlutron.service import job_runner as job_runner_mod
    from crawlutron.service import store_shutdown as store_shutdown_mod
    from crawlutron.transport import http_client_pool as http_mod
    from crawlutron_rest import main as main_mod
    from crawlutron_rest import sweep_lifecycle as sweep_mod
    from tests._lifespan_doubles import stub_heavy_teardown

    # Capture real closers before stub_heavy_teardown replaces them;
    # service_app tests pass close_stores=False to keep the singleton alive.
    real_browser = main_mod.close_browser_pool
    real_cffi = http_mod.close_cffi_session
    real_http = http_mod.close_async_http_client
    real_gate = engine_mod.resource_gate().close
    real_stores = store_shutdown_mod.close_app_stores
    real_runner = job_runner_mod.shutdown_job_runner
    real_sweep_stop = sweep_mod.stop_sweeps

    stub_heavy_teardown(monkeypatch, close_stores=False)

    closed: list[str] = []

    def _wrap(name: str, real) -> object:
        async def _close(*args, **kwargs) -> None:
            closed.append(name)
            await real(*args, **kwargs)

        return _close

    def _wrap_sync(name: str, real) -> object:
        def _close(*args, **kwargs) -> None:
            closed.append(name)
            real(*args, **kwargs)

        return _close

    monkeypatch.setattr(main_mod, "close_browser_pool", _wrap("browser_pool", real_browser))
    monkeypatch.setattr(http_mod, "close_cffi_session", _wrap("cffi", real_cffi))
    monkeypatch.setattr(http_mod, "close_async_http_client", _wrap("http_client", real_http))
    monkeypatch.setattr(engine_mod.resource_gate(), "close", _wrap_sync("gate", real_gate))
    monkeypatch.setattr(store_shutdown_mod, "close_app_stores", _wrap("stores", real_stores))
    monkeypatch.setattr(job_runner_mod, "shutdown_job_runner", _wrap("job_runner", real_runner))
    monkeypatch.setattr(sweep_mod, "stop_sweeps", _wrap("sweep_stop", real_sweep_stop))
    return closed


class TestLifespanUnwindOnStartupFailure:
    """Startup must unwind everything it successfully initialized, in reverse order."""

    async def test_failure_after_pool_init_unwinds_and_propagates(self, monkeypatch):
        """Inject a failure after browser pool init: every initialized resource is closed."""
        from crawlutron.runtime import metrics as metrics_mod
        from crawlutron.transport import browser_pool as browser_mod
        from crawlutron_rest import main as main_mod

        closed = _install_teardown_tracking(monkeypatch)

        initialized: list[str] = []

        async def _tracking_init_browser(settings):
            await browser_mod.initialize_browser_pool(settings)
            initialized.append("browser_pool")

        monkeypatch.setattr(main_mod, "initialize_browser_pool", _tracking_init_browser)

        class _FailingMetrics:
            async def bind_counters(self, _counters) -> None:
                raise RuntimeError("injected failure after pool init")

        def _raise_get_metrics():
            return _FailingMetrics()

        monkeypatch.setattr(metrics_mod, "get_metrics", _raise_get_metrics)

        app = fresh_app()

        with pytest.raises(RuntimeError, match="injected failure after pool init"):
            async with app.router.lifespan_context(app):
                pass

        assert "browser_pool" in initialized
        assert "browser_pool" in closed
        assert "cffi" in closed
        assert "http_client" in closed
        assert "gate" in closed
        assert "stores" in closed
        # job_runner was never started (failure precedes job recovery), so not closed.
        assert "job_runner" not in closed


class TestLifespanUnwindOnExceptionIntoBody:
    """An exception thrown into the lifespan body must still run shutdown."""

    async def test_exception_into_lifespan_body_runs_shutdown(self, monkeypatch):
        """Throw into the lifespan body: shutdown runs."""
        closed = _install_teardown_tracking(monkeypatch)

        app = fresh_app()

        lifespan_cm = app.router.lifespan_context(app)
        await lifespan_cm.__aenter__()  # This runs startup
        exc = RuntimeError("exception thrown into lifespan body")
        try:
            raise exc
        except RuntimeError:
            pass
        finally:
            await lifespan_cm.__aexit__(RuntimeError, exc, None)

        assert "browser_pool" in closed
        assert "cffi" in closed
        assert "http_client" in closed
        assert "gate" in closed
        assert "stores" in closed
        assert "job_runner" in closed


class TestLifespanPartialStartupShutdown:
    """Shutdown must tolerate partially-initialized state."""

    async def test_shutdown_with_only_first_step_completed_no_attributeerror(self, monkeypatch):
        """Failure at the first startup step: no AttributeError, resources closed."""
        from crawlutron_rest import main as main_mod

        closed = _install_teardown_tracking(monkeypatch)

        def _fail_install(_loop) -> None:
            raise RuntimeError("injected failure at first step")

        monkeypatch.setattr(main_mod, "install_default_executor", _fail_install)

        app = fresh_app()

        with pytest.raises(RuntimeError, match="injected failure at first step"):
            async with app.router.lifespan_context(app):
                pass

        # Shutdown still closes everything create_app built (non-tracked).
        # Browser pool and job runner were never started; not closed here.
        assert "browser_pool" not in closed
        assert "cffi" in closed
        assert "http_client" in closed
        assert "gate" in closed
        assert "stores" in closed
        assert "job_runner" not in closed


class TestLifespanTeardownOnce:
    """Each tracked resource is closed exactly once, on normal and failure paths."""

    async def test_each_resource_closed_exactly_once_normal(self, monkeypatch):
        """Normal shutdown: every initialized resource closed exactly once."""
        closed = _install_teardown_tracking(monkeypatch)

        app = fresh_app()
        async with app.router.lifespan_context(app):
            pass

        for name in ("browser_pool", "cffi", "http_client", "gate", "stores", "job_runner"):
            assert closed.count(name) == 1, f"{name} closed {closed.count(name)} times, expected 1"
        # Unwinding is REVERSED startup order: sweeps (the producer of runners) stop
        # before the runner drain. A forward unwind reds this and nothing else did.
        assert closed.index("sweep_stop") < closed.index("job_runner")

    async def test_each_resource_closed_exactly_once_failure(self, monkeypatch):
        """Failure after pool init: every initialized resource closed exactly once."""
        from crawlutron.runtime import metrics as metrics_mod
        from crawlutron.transport import browser_pool as browser_mod
        from crawlutron_rest import main as main_mod

        closed = _install_teardown_tracking(monkeypatch)

        async def _tracking_init_browser(settings):
            await browser_mod.initialize_browser_pool(settings)

        monkeypatch.setattr(main_mod, "initialize_browser_pool", _tracking_init_browser)

        class _FailingMetrics:
            async def bind_counters(self, _counters) -> None:
                raise RuntimeError("injected failure after pool init")

        def _raise_get_metrics():
            return _FailingMetrics()

        monkeypatch.setattr(metrics_mod, "get_metrics", _raise_get_metrics)

        app = fresh_app()

        with pytest.raises(RuntimeError, match="injected failure after pool init"):
            async with app.router.lifespan_context(app):
                pass

        # browser_pool started before failure: closed once. job_runner never started: not closed.
        # Non-tracked resources (cffi/http_client/gate/stores) always closed once.
        assert closed.count("browser_pool") == 1
        assert closed.count("job_runner") == 0
        for name in ("cffi", "http_client", "gate", "stores"):
            assert closed.count(name) == 1, f"{name} closed {closed.count(name)} times, expected 1"
