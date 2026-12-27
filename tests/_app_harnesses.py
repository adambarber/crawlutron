"""The one builder every harness app derives from: the app-shape contract. Every harness app mounts the same
middleware stack and exception handlers as ``service_app`` via ``install_error_surface``, so safety wiring
added to the real app cannot silently miss a test surface.
"""

from __future__ import annotations

from fastapi import FastAPI

__all__ = ["admit_app", "harness_app", "mount_concurrency_tracker", "mounted_app"]


def harness_app(*routers, safety_stack: bool = True) -> FastAPI:
    """A FastAPI app over ``routers`` carrying the service's safety stack."""
    from crawlutron.service.caller_auth import CALLER_QUOTA_ADMISSION
    from crawlutron_rest.main import install_error_surface

    app = FastAPI()
    for router in routers:
        app.include_router(router)
    if safety_stack:
        install_error_surface(app)
    if getattr(app.state, "caller_quota_admission", None) is None:
        app.state.caller_quota_admission = CALLER_QUOTA_ADMISSION
    if getattr(app.state, "effect_container", None) is None:
        from crawlutron.service.effects import EffectContainer

        app.state.effect_container = EffectContainer()
    if getattr(app.state, "configuration", None) is None:
        from crawlutron.config.settings import CrawlerSettings
        from crawlutron.config.settings_cache import ConfigurationSnapshot

        app.state.configuration = ConfigurationSnapshot(CrawlerSettings.from_mapping({}), None, ())
    return app


def mounted_app(client) -> FastAPI:
    """The ASGI app behind an httpx client built over an ASGI transport."""
    app = getattr(client._transport, "app", None)
    assert app is not None, "the client must ride an ASGI transport carrying an app"
    return app


def admit_app(settings=None) -> FastAPI:
    """The /v1/admit-only harness app: the admit router over the safety stack."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_rest.api.admit_router import router as admit_router
    from crawlutron_rest.api.dependencies import get_settings

    app = harness_app(admit_router)
    app.dependency_overrides[get_settings] = lambda: settings or CrawlerSettings.from_mapping({})
    return app


def mount_concurrency_tracker(client):
    """Return the app's sync-door register, wiring a production-shaped one when absent."""
    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker

    app = mounted_app(client)
    tracker = getattr(app.state, "concurrency_tracker", None)
    if tracker is None:
        tracker = CallerConcurrencyTracker()
        app.state.concurrency_tracker = tracker
    return tracker
