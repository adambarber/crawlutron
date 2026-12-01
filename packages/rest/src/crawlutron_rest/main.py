from __future__ import annotations

import asyncio
import logging
import os
import traceback
from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.runtime.app_module_ref import set_module_app_provider
from crawlutron.runtime.pressure_sizing import default_executor_workers
from crawlutron.service.effects import EffectContainer
from crawlutron.service.store_bootstrap import build_stores
from crawlutron.transport.browser_pool import (
    close_browser_pool,
    initialize_browser_pool,
)
from crawlutron.vocabulary.identity import SERVICE_ID, SERVICE_VERSION
from crawlutron_rest.policy import build_runtime_policy
from safe_url.address_class import is_loopback_bind

if TYPE_CHECKING:
    # Imported for annotations under type checking; the runtime import carries the real classes.
    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError
else:
    try:
        from fastapi import FastAPI
        from fastapi.exceptions import RequestValidationError
    except ImportError:
        # FastAPI optional at import time: FastAPI -> None, exceptions -> Exception.
        FastAPI = None
        RequestValidationError = Exception

from crawlutron.runtime.logging_config import configure_service_logging
from crawlutron_rest.discovery.agent_hints import create_agent_hints_router
from crawlutron_rest.discovery.capabilities import create_capabilities_router
from crawlutron_rest.discovery.health import create_health_router
from crawlutron_rest.discovery.well_known import create_well_known_router
from crawlutron_rest.sweep_lifecycle import start_sweeps, stop_sweeps

_TeardownStep = tuple[str, Callable[[], Awaitable[None]]]


async def _run_shutdown_steps(steps: Sequence[_TeardownStep]) -> None:
    """Run every teardown step; one failure must not decide what else is released."""
    failures: list[str] = []
    for name, step in steps:
        try:
            await step()
        except Exception:
            failures.append(f"{name}: {traceback.format_exc(limit=1).strip().splitlines()[-1]}")
    if failures:
        raise RuntimeError("shutdown steps failed: " + " | ".join(failures))


def create_app(settings: CrawlerSettings | None = None) -> FastAPI:
    """Build the wired service app; importing stays side-effect free."""
    if FastAPI is None:
        raise RuntimeError("create_app requires FastAPI, which is not importable here")
    settings = settings or get_cached_settings()
    stores = build_stores(settings)
    job_store = stores.job_store
    result_store = stores.result_store
    spill_store = stores.spill_store
    watch_store = stores.watch_store
    caller_key_store = stores.caller_key_store
    audit_store = stores.audit_store
    database_path = str(stores.job_store.db_path)
    _configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        startup_steps: list[tuple[str, Callable[[], Awaitable[None]]]] = []
        try:
            await _startup_services(app, settings, database_path, startup_steps)
            yield
        finally:
            await _shutdown_services(app, startup_steps)

    app = _build_app(
        settings,
        job_store=job_store,
        result_store=result_store,
        spill_store=spill_store,
        watch_store=watch_store,
        caller_key_store=caller_key_store,
        audit_store=audit_store,
        lifespan=lifespan,
    )
    app.state.runtime_policy = build_runtime_policy(settings)
    from crawlutron_rest.api.exempt_route_boot import validate_exempt_routes

    validate_exempt_routes(app)
    return app


def _configure_logging(settings: CrawlerSettings) -> logging.Logger:
    if settings.log_file_path:
        os.makedirs(os.path.dirname(settings.log_file_path) or ".", exist_ok=True)
    logger = configure_service_logging(
        service_name=SERVICE_ID,
        log_level=settings.log_level,
        log_file_path=settings.log_file_path,
        log_file_max_bytes=settings.log_file_max_bytes,
        log_file_backup_count=settings.log_file_backup_count,
    )
    return logger


def warn_if_bound_off_loopback(host: str) -> None:
    """Warn at startup when the API is reachable from off the machine."""
    if is_loopback_bind(host):
        return
    logging.getLogger(SERVICE_ID).warning(
        "Binding to %s exposes the crawl API on the network; anonymous callers "
        "share the default bucket and issuance/revocation need CRAWLUTRON_KEY_ADMIN_TOKEN. "
        "Bind 127.0.0.1, or publish only to loopback as docker-compose.yml does.",
        (host or "").strip(),
    )


def _build_app(
    settings: CrawlerSettings,
    *,
    job_store,
    result_store,
    spill_store,
    watch_store,
    caller_key_store,
    audit_store,
    lifespan,
) -> FastAPI:
    """Construct the FastAPI app: state, middleware, handlers, and routers."""
    app = FastAPI(
        title="Crawlutron Execution Service",
        lifespan=lifespan,
        description=(
            "Localhost-only policy-driven crawler execution service for automated script callers. "
            "GET /health is liveness; GET /ready reports crawl saturation without implying process death. "
            "Blocking HTTP, document extraction, and synchronous browser work run off the FastAPI event "
            "loop so liveness stays responsive during crawls. Clients submit resolved crawl policies and "
            "inspect per-URL provenance rather than mutating host policy automatically. The service "
            "classifies challenge/login/paywall outcomes but does not bypass, solve, outsource, rotate "
            "identities, rotate proxies, or inject credentials."
        ),
        version=SERVICE_VERSION,
        contact={"name": SERVICE_ID},
        license_info={"name": "MIT License"},
        openapi_tags=_openapi_tags(),
    )
    _stash_state(
        app,
        settings,
        job_store,
        result_store,
        spill_store,
        watch_store,
        caller_key_store,
        audit_store,
    )
    install_error_surface(app)
    _include_routers(app)
    return app


def _openapi_tags() -> list[dict[str, str]]:
    """The service's OpenAPI tag groups, in the order the docs render them."""
    return [
        {
            "name": "Health",
            "description": "Liveness and crawl-capacity readiness endpoints for local orchestration.",
        },
        {
            "name": "Discovery",
            "description": "Machine-readable service capabilities and AI agent guidance.",
        },
        {
            "name": "Crawler",
            "description": "Browser render and universal policy-driven crawl execution endpoints.",
        },
        {
            "name": "Search",
            "description": "Web search front-end discovery via the configured provider.",
        },
        {
            "name": "MCP",
            "description": "Model Context Protocol 2026-07-28 endpoint exposing crawler tools.",
        },
    ]


def _stash_state(
    app,
    settings,
    job_store,
    result_store,
    spill_store,
    watch_store,
    caller_key_store,
    audit_store,
) -> None:
    """Stash shared dependencies on ``app.state`` for the router dependencies."""
    app.state.crawler_settings = settings
    app.state.job_store = job_store
    app.state.result_store = result_store
    app.state.spill_store = spill_store
    app.state.watch_store = watch_store
    app.state.caller_key_store = caller_key_store
    app.state.audit_store = audit_store
    from crawlutron.service.caller_auth import CALLER_QUOTA_ADMISSION
    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker

    app.state.caller_quota_admission = CALLER_QUOTA_ADMISSION
    from crawlutron.runtime import process_state

    tracker = CallerConcurrencyTracker(coordination_db_path=str(job_store.db_path))
    app.state.concurrency_tracker = tracker
    process_state.register(
        "crawlutron.service.caller_concurrency",
        tracker.reset,
        tracker.has_state,
    )
    app.state.effect_container = EffectContainer()


def install_error_surface(app) -> None:
    """Middleware and exception handlers every response path funnels through."""
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from crawlutron.service.errors import DomainError
    from crawlutron_rest.api.exceptions import (
        domain_error_handler,
        http_exception_handler,
        validation_exception_handler,
    )
    from crawlutron_rest.api.middleware import limit_request_body, reject_hostile_origin
    from crawlutron_rest.api.throttle import throttle_anonymous_surfaces

    app.middleware("http")(reject_hostile_origin)
    app.middleware("http")(limit_request_body)
    # Last registered = outermost: the meter sees all requests; 413/403 rejections never escape the budget.
    app.middleware("http")(throttle_anonymous_surfaces)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(DomainError, domain_error_handler)
    # 404/405 raise Starlette's base HTTPException; register base + Exception for the last-resort 500.
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, http_exception_handler)


def _include_routers(app) -> None:
    """Mount every feature router, health first, MCP last."""
    health_router, _ = create_health_router()
    app.include_router(health_router)

    app.include_router(create_capabilities_router())
    app.include_router(create_agent_hints_router())
    app.include_router(create_well_known_router())
    from crawlutron_rest.api.mcp_router import router as mcp_router
    from crawlutron_rest.api.router_registry import ROUTER_MODULES

    for feature_router in ROUTER_MODULES:
        app.include_router(feature_router)
    app.include_router(mcp_router)


if FastAPI is not None:
    # Declared once so both branches agree: the module-level app is ``FastAPI | None`` by construction.
    app: FastAPI | None

    _module_app: FastAPI | None = None

    def __getattr__(name: str):
        """Lazily build the ASGI app on first attribute access.

        Nothing constructs at import; ``app`` discovery triggers one create_app().
        """
        global _module_app
        if name == "app":
            if _module_app is None:
                _module_app = create_app()
            return _module_app
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

else:
    # FastAPI is None here (optional import failed): no app to build; module-level ``app`` is None.
    app = None


def install_default_executor(loop: asyncio.AbstractEventLoop) -> None:
    """Size the shared asyncio.to_thread executor once; installs a derived, named bound."""
    from concurrent.futures import ThreadPoolExecutor

    try:
        executor = ThreadPoolExecutor(max_workers=default_executor_workers(), thread_name_prefix="asyncio")
        loop.set_default_executor(executor)
    except Exception:
        # Sizing never takes down startup: the loop keeps its implicit default.
        logging.getLogger(__name__).warning("default_executor_install_failed", exc_info=True)


async def _startup_services(
    _app: FastAPI,
    settings: CrawlerSettings,
    database_path: str,
    startup_steps: list[tuple[str, Callable[[], Awaitable[None]]]],
) -> None:
    """Start sampler, pools, cookies, metrics, jobs, watches; steps record for symmetric unwinding."""
    install_default_executor(asyncio.get_running_loop())
    from crawlutron.orchestration.engine import resource_gate
    from crawlutron.runtime.readiness_state import READINESS_STATE

    # Readiness saturation comes from the live gate, not metrics gauges.
    READINESS_STATE.set_utilization_sampler(
        lambda: (resource_gate().memory_ratio(), resource_gate().cpu_ratio())
    )

    async def _clear_readiness_sampler() -> None:
        READINESS_STATE.set_utilization_sampler(None)

    startup_steps.append(("readiness_sampler", _clear_readiness_sampler))
    # Gate has no loop at import; start its lag probe here; standard shutdown step closes it.
    resource_gate().start_lag_probe()

    # Bind exposure is a property of the bind, true before the first request.
    warn_if_bound_off_loopback(settings.host)

    # One browser pool only; no second pool global.
    await initialize_browser_pool(settings)
    from crawlutron.transport.browser_pool import close_browser_pool

    startup_steps.append(("browser_pool", close_browser_pool))
    _load_cookie_jar(settings, _app, database_path)
    await _bind_metrics(database_path)
    from crawlutron.runtime.metrics import unbind_metric_counters

    async def _unbind_metrics() -> None:
        unbind_metric_counters()

    startup_steps.append(("metric_counters", _unbind_metrics))
    from crawlutron_rest.api.throttle import shared_throttle

    shared_throttle().bind_shared_db(database_path)

    async def _unbind_throttle() -> None:
        shared_throttle().unbind_shared_db()

    startup_steps.append(("shared_throttle", _unbind_throttle))
    await _recover_jobs_and_start_sweep(_app, settings, startup_steps)


async def _bind_metrics(database_path: str) -> None:
    """Bind shared-store counters to the coordination DB; /metrics reports the service."""
    from crawlutron.runtime.metrics import get_metrics
    from crawlutron.storage.coordination_counters import CoordinationCounters

    await get_metrics().bind_counters(CoordinationCounters(database_path))


async def _recover_jobs_and_start_sweep(
    _app: FastAPI,
    settings: CrawlerSettings,
    startup_steps: list[tuple[str, Callable[[], Awaitable[None]]]],
) -> None:
    """Rewind crash orphans, resume PENDING jobs, start sweeps; the shutdown
    event is minted here, not at import."""
    from crawlutron.service.job_recovery import recover_and_start_pending_jobs
    from crawlutron.service.job_runner import start_job

    shutdown_event = asyncio.Event()
    _app.state.shutdown_event = shutdown_event

    async def _set_shutdown_event() -> None:
        shutdown_event.set()

    startup_steps.append(("shutdown_event", _set_shutdown_event))
    await recover_and_start_pending_jobs(_app.state.job_store, settings, shutdown_event, start_job)
    await start_sweeps(_app, settings, shutdown_event)
    from crawlutron.service.job_runner import shutdown_job_runner

    startup_steps.append(("job_runner", shutdown_job_runner))
    from crawlutron_rest.sweep_lifecycle import stop_sweeps

    sweep_scope = getattr(_app.state, "sweep_scope", None)
    if sweep_scope is not None:

        async def _stop_sweeps_scope() -> None:
            await stop_sweeps(sweep_scope)

        startup_steps.append(("sweep_scope", _stop_sweeps_scope))


def _load_cookie_jar(settings: CrawlerSettings, _app: FastAPI, database_path: str) -> None:
    """Load the shared cookie jar when persistence is on; backed by the
    shared coordination store, not a JSON rewrite.
    """
    if not settings.cookie_persistence_enabled:
        return
    os.makedirs(settings.cache_dir, exist_ok=True)
    from crawlutron.storage.coordination_cookies import SharedCookieStore
    from crawlutron.transport import cookie_jar as cookie_jar_module
    from crawlutron.transport.cookie_jar import CookieJar

    jar = CookieJar(SharedCookieStore(database_path))
    jar.import_file_into(settings.cookie_jar_path)
    cookie_jar_module.set_global_cookie_jar(jar)
    _app.state.cookie_jar = jar


def module_app() -> FastAPI | None:
    """The lazily built module singleton's ASGI app, or None before discovery."""
    return _module_app


set_module_app_provider(module_app)


async def _shutdown_services(
    _app: FastAPI,
    startup_steps: list[tuple[str, Callable[[], Awaitable[None]]]],
) -> None:
    """Stop the world FIRST: teardown runs in reverse of startup.
    Tolerates partially-initialized state (missing shutdown_event, etc.).
    """
    from crawlutron.runtime.readiness_state import READINESS_STATE

    # First, run the tracked startup steps in reverse (symmetric unwinding)
    for name, step in reversed(startup_steps):
        try:
            result = step()
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            # Log but continue unwinding; one failure must not block others
            logging.getLogger(__name__).warning("startup step unwind failed: %s", name, exc_info=True)

    # Teardown steps for resources created lazily or not tracked in startup_steps.
    sweep_scope = getattr(_app.state, "sweep_scope", None)
    if sweep_scope is not None:
        try:
            await stop_sweeps(sweep_scope)
        except Exception:
            logging.getLogger(__name__).warning("stop_sweeps failed", exc_info=True)

    from crawlutron.service.job_runner import shutdown_job_runner

    try:
        await shutdown_job_runner()
    except Exception:
        logging.getLogger(__name__).warning("shutdown_job_runner failed", exc_info=True)

    await _standard_shutdown_steps(_app)

    # Symmetry with set_utilization_sampler(...): release the closed gate's sampler.
    READINESS_STATE.set_utilization_sampler(None)


async def _standard_shutdown_steps(_app: FastAPI) -> None:
    """Close pools and stores; one failing step never skips the next close."""
    from crawlutron.orchestration.engine import resource_gate
    from crawlutron.transport.http_client_pool import close_async_http_client, close_cffi_session

    async def _close_gate() -> None:
        resource_gate().close()

    from crawlutron.service.store_shutdown import close_app_stores

    async def _close_app_stores_step() -> None:
        await close_app_stores(_app)

    async def _unbind_metric_counters() -> None:
        from crawlutron.runtime.metrics import unbind_metric_counters

        unbind_metric_counters()

    async def _unbind_shared_throttles() -> None:
        from crawlutron_rest.api.throttle import shared_throttle

        shared_throttle().unbind_shared_db()

    # Every step is attempted; a close() that raises partway leaks every pool below it.
    await _run_shutdown_steps(
        (
            ("close_async_http_client", close_async_http_client),
            ("close_cffi_session", close_cffi_session),
            ("close_browser_pool", close_browser_pool),
            ("resource_gate.close", _close_gate),
            # Stores create_app built hold long-lived connections; shutdown closes them (no GC reliance #838).
            ("close_app_stores", _close_app_stores_step),
            ("unbind_metric_counters", _unbind_metric_counters),
            ("unbind_shared_throttles", _unbind_shared_throttles),
        )
    )
