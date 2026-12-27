"""The one way a test obtains the service's ASGI app: ``crawlutron_rest.main`` declares the
global as ``FastAPI | None`` (right for a module that may lack FastAPI), but a
caller needs a real app, so the narrowing lives here once instead of per site.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from fastapi import FastAPI
from httpx import AsyncClient

from scripts.walk_primitives import files_on_disk
from tests.chokepoint_paths import REPO_ROOT

if TYPE_CHECKING:
    import sqlite3

    from crawlutron.config.settings import CrawlerSettings


def suite_scratch_roots() -> tuple[Path, ...]:
    """Temp root plus the env-configured cache/log homes the suite may use."""
    roots = [Path(tempfile.gettempdir()).resolve()]
    cache_env = os.environ.get("CRAWLUTRON_CACHE_DIR")
    if cache_env:
        roots.append(Path(cache_env).resolve())
    log_env = os.environ.get("CRAWLUTRON_LOG_FILE")
    if log_env:
        roots.append(Path(log_env).resolve().parent)
    return tuple(roots)


def _refuse_unscratch_path(context: str, field: str, raw: str) -> None:
    """Refuse a full-app settings path that would write into the repository or elsewhere."""
    target = Path(raw).expanduser().resolve()
    repo = REPO_ROOT.resolve()
    if target.is_relative_to(repo):
        raise ValueError(
            f"{context}: {field} {target} resolves inside the repository {repo}; "
            "use tmp_path or the suite scratch dir"
        )
    roots = suite_scratch_roots()
    if not any(target.is_relative_to(root) for root in roots):
        allowed = ", ".join(str(root) for root in roots)
        raise ValueError(
            f"{context}: {field} {target} resolves outside the suite scratch roots ({allowed}); "
            "use tmp_path or the suite scratch dir"
        )


def _checked_settings(settings: CrawlerSettings | None, context: str) -> CrawlerSettings:
    """Resolve the effective settings and refuse repo or non-scratch cache/log paths."""
    from crawlutron.config.settings_cache import get_cached_settings

    effective = settings if settings is not None else get_cached_settings()
    _refuse_unscratch_path(context, "cache_dir", effective.cache_dir)
    _refuse_unscratch_path(context, "log_file", effective.log_file)
    return effective


def repo_artifact_snapshot() -> tuple[tuple[str, bool, int, int], ...]:
    """Relative path, existence, mtime and size stamps for repo cache/ and logs/ trees."""
    stamps: list[tuple[str, bool, int, int]] = []
    for root_name in ("cache", "logs"):
        root = REPO_ROOT / root_name
        if not root.exists():
            stamps.append((root_name, False, 0, 0))
            continue
        info = root.stat()
        stamps.append((root_name, True, info.st_mtime_ns, info.st_size))
        for path in files_on_disk(root, "*"):
            entry_info = path.stat()
            relative = path.relative_to(REPO_ROOT).as_posix()
            stamps.append((relative, True, entry_info.st_mtime_ns, entry_info.st_size))
    return tuple(stamps)


def assert_settings_point_at(settings: CrawlerSettings, *, cache_dir: Path, log_file: Path) -> None:
    """Assert settings carry the exact expected cache and log paths."""
    assert Path(settings.cache_dir).resolve() == cache_dir.resolve()
    assert Path(settings.log_file).resolve() == log_file.resolve()


def checked_create_app(settings: CrawlerSettings | None = None, *, policy_file=None) -> FastAPI:
    """Create a fresh app through the scratch-path guard."""
    from crawlutron_rest.main import create_app

    return create_app(_checked_settings(settings, "create_app"), policy_file=policy_file)


def checked_create_app_from_env(*, policy_file=None) -> FastAPI:
    """Create the env-resolved app with an explicit policy, guarding scratch paths first."""
    from crawlutron_rest.main import create_app

    _checked_settings(None, "create_app_from_env")
    return create_app(policy_file=policy_file)


class _StoreWithConn(Protocol):
    _conn: sqlite3.Connection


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

    return create_app(_checked_settings(None, "fresh_app"))


def assert_store_in_scratch(app: FastAPI, *, attr: str) -> None:
    """The app's store named ``attr`` must live under the suite scratch cache dir."""
    import os
    from pathlib import Path

    db_path = getattr(app.state, attr).db_path.resolve()
    scratch = Path(os.environ["CRAWLUTRON_CACHE_DIR"]).resolve()
    assert db_path.is_relative_to(scratch), f"{db_path} must live under {scratch}"


def app_state_stores(app: FastAPI) -> tuple[_StoreWithConn, ...]:
    """Every sqlite-backed store the app exposes on its state."""
    return (
        app.state.job_store,
        app.state.result_store,
        app.state.spill_store,
        app.state.watch_store,
        app.state.caller_key_store,
        app.state.audit_store,
    )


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
    *,
    policy_file=None,
) -> AsyncGenerator[tuple[FastAPI, AsyncClient], None]:
    """Serve a fresh app over ASGI, then close the stores create_app opened.

    ASGITransport never runs lifespan, so without this door a fresh app's
    sqlite handles survive until GC and can trip the session leak ledger.
    """
    from crawlutron.service.store_shutdown import close_app_stores
    from crawlutron_rest.main import create_app
    from tests._async_harnesses import serve

    app = create_app(_checked_settings(settings, "serve_fresh_app"), policy_file=policy_file)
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
    monkeypatch.setenv("CRAWLUTRON_LOG_FILE", str(tmp_path / "crawlutron.log"))
    stub_heavy_teardown(monkeypatch)
    return create_app(_checked_settings(None, "wired_app"))
