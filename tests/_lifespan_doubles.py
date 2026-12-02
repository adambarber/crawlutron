"""Lifespan teardown doubles: observe each close and still release the pool.

A test driving the real lifespan must not leave connections behind, so the
closers it substitutes record the call and then run the production closer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from crawlutron.runtime.readiness_state import ReadinessState

if TYPE_CHECKING:
    import pytest
    from fastapi import FastAPI

#: Every app a lifespan test booted through `create_app`. Its own lifespan closes its
#: stores at exit; the session-end sweep is the fallback for apps whose lifespan never ran.
_BOOTED_APPS: list[FastAPI] = []


def track_booted_app(app: FastAPI) -> None:
    """Register an app for the session-end sweep's fallback close."""
    _BOOTED_APPS.append(app)


def take_booted_apps() -> list[FastAPI]:
    """Hand the registered apps to the session-end sweep's fallback close, once."""
    apps = list(_BOOTED_APPS)
    _BOOTED_APPS.clear()
    return apps


class _ObservedReadiness(ReadinessState):
    """Readiness state that also records the close steps the double performed."""

    def __init__(self) -> None:
        super().__init__()
        self.closed_steps: list[str] = []


def stub_heavy_teardown(monkeypatch: pytest.MonkeyPatch, *, close_stores: bool = True) -> _ObservedReadiness:
    """Install a fresh readiness state and recording, releasing teardown steps.

    Every closer records and then really closes, fresh-app stores included;
    pass ``close_stores=False`` to leave shared-singleton stores alone.
    """
    import crawlutron_rest.main as main_mod
    from crawlutron.runtime import readiness_state as readiness_mod
    from crawlutron.service import job_runner as job_runner_mod
    from crawlutron.service import store_shutdown as store_shutdown_mod
    from crawlutron.transport import http_client_pool as http_mod

    fresh = _ObservedReadiness()
    real_stores_close = store_shutdown_mod.close_app_stores

    def _releasing(name: str, real):
        async def _close(*args, **kwargs) -> None:
            fresh.closed_steps.append(name)
            await real(*args, **kwargs)

        return _close

    async def _stores_close(*args, **kwargs) -> None:
        fresh.closed_steps.append("stores")

    monkeypatch.setattr(readiness_mod, "READINESS_STATE", fresh)
    monkeypatch.setattr(
        job_runner_mod, "shutdown_job_runner", _releasing("job_runner", job_runner_mod.shutdown_job_runner)
    )
    monkeypatch.setattr(
        http_mod, "close_async_http_client", _releasing("http_client", http_mod.close_async_http_client)
    )
    monkeypatch.setattr(http_mod, "close_cffi_session", _releasing("cffi", http_mod.close_cffi_session))
    monkeypatch.setattr(main_mod, "close_browser_pool", _releasing("browser", main_mod.close_browser_pool))
    stores_step = _releasing("stores", real_stores_close) if close_stores else _stores_close
    monkeypatch.setattr(store_shutdown_mod, "close_app_stores", stores_step)
    return fresh
