"""The one way a test obtains the service's ASGI app: ``crawlutron_rest.main`` declares the
global as ``FastAPI | None`` (right for a module that may lack FastAPI), but a
caller needs a real app, so the narrowing lives here once instead of per site.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI
from httpx import AsyncClient

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings


def service_app() -> FastAPI:
    """The module-level ASGI app, proven present; without FastAPI the module builds
    no app, and reaching through ``None`` would surface a confusing AttributeError
    several frames from the real cause.
    """
    from crawlutron_rest.main import app

    assert app is not None, (
        "crawlutron_rest.main built no ASGI app -- FastAPI is not importable in this environment"
    )
    return app


def fresh_app() -> FastAPI:
    """A NEWLY constructed app (create_app), not the cached module-level one."""
    from crawlutron_rest.main import create_app

    return create_app()


def close_fresh_app(app: FastAPI) -> None:
    """Close every store a ``create_app`` build opened, tracker included.

    The sync teardown spelling for tests that hold a freshly built app.
    """
    import asyncio

    from crawlutron.service.store_shutdown import close_app_stores

    asyncio.run(close_app_stores(app))


@asynccontextmanager
async def serve_fresh_app(
    settings: CrawlerSettings | None = None,
) -> AsyncGenerator[tuple[FastAPI, AsyncClient], None]:
    """Serve a fresh app over ASGI, then close the stores create_app opened.

    ASGITransport never runs lifespan, so without this door a fresh app's
    sqlite handles survive until GC and can trip the session leak ledger.
    """
    from crawlutron.service.store_shutdown import close_app_stores
    from crawlutron_rest.main import create_app
    from tests._async_harnesses import serve

    app = create_app(settings)
    try:
        async with serve(app) as client:
            yield app, client
    finally:
        await close_app_stores(app)


def wired_app(monkeypatch, tmp_path) -> FastAPI:
    """A fresh app pointed at a tmp cache dir with the heavy teardown stubbed:
    the lifespan-wiring setup the cache/spill sweep tests share.

    This app's stores are fresh, so its real store close runs at shutdown.
    """
    from crawlutron_rest.main import create_app
    from tests._lifespan_doubles import stub_heavy_teardown

    monkeypatch.setenv("CRAWLUTRON_CACHE_DIR", str(tmp_path))
    stub_heavy_teardown(monkeypatch)
    return create_app()
