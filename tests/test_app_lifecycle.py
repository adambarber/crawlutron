"""App lifecycle edge cases: import failures, lifespan startup/shutdown paths."""

import asyncio
import dataclasses
import logging
import sys
from pathlib import Path

import pytest

from crawlutron.config.settings import CrawlerSettings
from tests._app_factory import service_app
from tests._assertions import assert_pool_unavailable
from tests._job_harnesses import post_render_with_pool
from tests._lifespan_doubles import stub_heavy_teardown, track_booted_app


@pytest.fixture(autouse=True)
def _fresh_doc_pool_for_real_lifespan(monkeypatch):
    """The doc pool no longer exists (extraction runs through crawlutron_extract),
    so this isolation fixture is a no-op shim kept for fixture ordering."""
    yield


def _booted_app(monkeypatch, *, workers: str | None = None, cookie_jar_path: str | None = None):
    """The real lifespan, with the cookie jar backed by the shared store.

    The fleet boot and shared database need a RUNNING service; written twice,
    the two setups drifted into being different."""
    from tests._app_factory import checked_create_app

    if workers is not None:
        monkeypatch.setenv("CRAWLUTRON_WORKERS", workers)
    settings = dataclasses.replace(CrawlerSettings.from_mapping(), cookie_persistence_enabled=True)
    if cookie_jar_path is not None:
        settings = dataclasses.replace(settings, cookie_jar_path=cookie_jar_path)
    stub_heavy_teardown(monkeypatch)
    app = checked_create_app(settings)
    track_booted_app(app)
    return app


def _database_file(store) -> Path:
    """The resolved on-disk file a store owns, from its public db_path."""
    return Path(store.db_path).resolve()


class TestMultiWorkerInvariants:
    """`CRAWLUTRON_WORKERS > 1` is supported; these are the properties that make it so.

    The cookie jar, /metrics counters and the gate's ceilings were per-process;
    each now derives from shared state divided by worker count."""

    async def test_the_lifespan_boots_a_four_worker_fleet(self, monkeypatch):
        """The refusal is gone, so prove the boot rather than the absence of a token.

        A source read cannot see a reintroduced guard and does not prove the
        service starts; driving the real lifespan asserts what startup built."""
        from crawlutron.storage.coordination_cookies import SharedCookieStore

        app = _booted_app(monkeypatch, workers="4")

        async with app.router.lifespan_context(app):
            # The store the jar landed on is the multi-worker claim itself.
            assert isinstance(app.state.cookie_jar.store, SharedCookieStore)

    def test_the_worker_count_reaches_the_production_budget_wiring(self, monkeypatch):
        """The division has to be where the pools are built, not only in the helpers.

        A correct `derive_browser_pool_size` that production never calls is an
        unused function and an over-subscribed fleet.
        """
        from crawlutron.runtime.pressure_sizing import derive_browser_pool_size, derived_browser_pool_ceiling

        monkeypatch.setenv("CRAWLUTRON_WORKERS", "4")
        monkeypatch.setenv("CRAWLUTRON_BROWSER_POOL_SIZE", "")
        monkeypatch.setattr("crawlutron.runtime.resource_budget.available_cpus", lambda: 8.0)
        fleet = derived_browser_pool_ceiling(16 * 1024**3)
        per_worker = derive_browser_pool_size(16 * 1024**3)
        assert per_worker == fleet // 4
        assert per_worker * 4 <= fleet

    async def test_every_store_shares_the_one_database_path(self, monkeypatch):
        """The stores must share one file, or the sharing is only nominal.

        A per-process path would pass each store's own test; the path is read
        from each live connection's ``PRAGMA database_list``, not the argument."""
        from crawlutron.runtime.metrics import get_metrics
        from crawlutron.storage.coordination_cookies import SharedCookieStore
        from crawlutron.storage.coordination_counters import CoordinationCounters
        from crawlutron.transport.cookie_jar import CookieJar

        app = _booted_app(monkeypatch)
        settings = app.state.crawler_settings
        job_store, result_store = app.state.job_store, app.state.result_store

        async with app.router.lifespan_context(app):
            jar = app.state.cookie_jar
            counters = get_metrics().counters

        assert isinstance(jar, CookieJar)
        assert isinstance(jar.store, SharedCookieStore)
        assert isinstance(counters, CoordinationCounters)

        opened = {
            "job_store": _database_file(job_store),
            "result_store": _database_file(result_store),
            "cookie_jar": _database_file(jar.store),
            "counters": _database_file(counters),
        }

        expected = Path(settings.cache_dir, "crawler.db").resolve()
        assert expected.name == "crawler.db", settings.cache_dir
        for name, path in opened.items():
            assert path == expected, f"{name} opened {path}, not {expected}"


class TestAppLifecycleEdges:
    """Cover remaining branches in main.py"""

    async def test_a_legacy_cookie_file_boots_without_a_key(self, monkeypatch, tmp_path, caplog):
        """An upgrading deployment with no key still starts; its cookies are dropped, not fatal."""
        from crawlutron.runtime.metrics import get_metrics
        from crawlutron.storage.coordination_cookies import CookiePersistenceRefused
        from crawlutron.transport.cookie_jar import CookieJar
        from tests._policy_factories import canonical

        legacy = tmp_path / "cookie_jar.json"
        legacy.write_text('{"example.com": {"session": "SECRET123"}}', encoding="utf-8")
        app = _booted_app(monkeypatch, cookie_jar_path=str(legacy))

        caplog.set_level(logging.WARNING)
        async with app.router.lifespan_context(app):
            jar = app.state.cookie_jar
            assert isinstance(jar, CookieJar)
            assert jar.store is not None and jar.store.refused_writes >= 1
            assert isinstance(jar.store.last_refusal, CookiePersistenceRefused)
            # The drop must reach an operator surface, not only this object: the
            # gauge is that report, and its value is the count that was refused.
            assert jar.store.refused_writes == 1, jar.store.refused_writes
            text = await get_metrics().as_prometheus(caller_detail=False)
            assert "crawler_cookie_writes_refused 1" in text, text
            target = canonical("http://example.com/")
            await jar.aadd_cookie_header(target, "fresh=1; Path=/")  # a request still succeeds
            assert await jar.acookie_header_for(target) == ""
            slots = await asyncio.to_thread(jar.store.slots_for_namespace, "")
            # An unkeyed store may keep an emptied host row; what must never persist is a cookie.
            assert all(not cookies for cookies in slots.values()), slots
        # The boot itself names the misconfiguration before the first request.
        assert "cookie_persistence_unconfigured" in caplog.text

    async def test_a_keyed_cookie_store_persists_without_a_refusal(self, monkeypatch, tmp_path, caplog):
        """The quiet half: a configured key persists writes and counts no refusal."""
        from crawlutron.runtime.metrics import get_metrics
        from tests._policy_factories import canonical

        monkeypatch.setenv("CRAWLUTRON_COOKIE_ENCRYPTION_KEY", "test-cookie-key")
        app = _booted_app(monkeypatch, cookie_jar_path=str(tmp_path / "absent.json"))

        caplog.set_level(logging.WARNING)
        async with app.router.lifespan_context(app):
            jar = app.state.cookie_jar
            assert jar.store is not None
            target = canonical("http://example.com/")
            await jar.aadd_cookie_header(target, "persisted=1; Path=/")
            assert "persisted=1" in await jar.acookie_header_for(target)
            assert jar.store.refused_writes == 0
            text = await get_metrics().as_prometheus(caller_detail=False)
            assert "crawler_cookie_writes_refused 0" in text, text
        # A configured key is not a misconfiguration, so the boot stays quiet.
        assert "cookie_persistence_unconfigured" not in caplog.text

    def test_main_import_error_handling(self, monkeypatch):
        """Re-import with fastapi unimportable so the module's ImportError branch
        actually runs: FastAPI -> None and unknown attributes raise AttributeError."""
        import importlib

        import crawlutron_rest.main as main_mod
        from tests.conftest import close_module_app_stores

        # A reload resets the lazy singleton, so an app built earlier this session would
        # be dropped with its seven store connections still open (#1717).
        close_module_app_stores()

        class _BrokenFastAPI:
            def __getattr__(self, name):
                raise ImportError("fastapi unavailable (#630)")

        monkeypatch.setitem(sys.modules, "fastapi", _BrokenFastAPI())
        monkeypatch.setitem(sys.modules, "fastapi.exceptions", _BrokenFastAPI())
        fresh = importlib.reload(main_mod)
        try:
            assert fresh.app is None, "the ImportError fallback must leave app None"
            with pytest.raises(AttributeError):
                _ = fresh.nonexistent_attribute
        finally:
            # Restore before monkeypatch's own undo so the autouse teardown sees a healthy
            # module; pop the stale ``app = None`` binding so the lazy builder re-arms.
            monkeypatch.undo()
            main_mod.__dict__.pop("app", None)
            importlib.reload(main_mod)

    def test_close_module_app_stores_closes_booted_apps_without_the_module_app(self):
        """An unavailable module app must not skip closing apps already booted (#1110)."""
        import importlib
        import sqlite3

        import crawlutron_rest.main as main_mod
        from tests import _app_factory
        from tests._app_factory import fresh_app
        from tests._lifespan_doubles import track_booted_app
        from tests.conftest import close_module_app_stores

        # Build the module app (and its stores) now, then drop it so this test owns its state.
        _ = _app_factory.service_app()
        close_module_app_stores()

        app = fresh_app()
        track_booted_app(app)
        stores = [
            app.state.job_store,
            app.state.result_store,
            app.state.spill_store,
            app.state.watch_store,
            app.state.caller_key_store,
            app.state.audit_store,
        ]
        for store in stores:
            store._conn.execute("SELECT 1")

        def _module_app_unavailable():
            raise AssertionError("the module app is unavailable in this environment")

        real_service_app = _app_factory.service_app
        _app_factory.service_app = _module_app_unavailable
        try:
            close_module_app_stores()
        finally:
            # Re-arm the shared lazy app: its stores were closed above and later tests use them.
            main_mod.__dict__.pop("app", None)
            importlib.reload(main_mod)
            _app_factory.service_app = real_service_app

        for store in stores:
            with pytest.raises(sqlite3.ProgrammingError):
                store._conn.execute("SELECT 1")

    async def test_render_endpoint_value_error(self, async_client):
        # Own the premise explicitly: ordering must never decide it.
        assert_pool_unavailable(await post_render_with_pool(async_client, None, "invalid"))

    async def test_render_endpoint_success(self, async_client):
        # Missing 'url' triggers the standardized 422 validation envelope
        resp = await async_client.post("/v1/render", json={})
        assert resp.status_code == 422
        body = resp.json()
        assert body["code"] == "validation_error"
        assert isinstance(body["details"]["errors"], list)

    async def test_crawl_endpoint_webhook_error(self, async_client, caplog, monkeypatch):
        # Crawl a valid URL whose webhook is undeliverable: best-effort delivery
        # must not crash the request, and the loss must be recorded.
        from crawlutron.service import async_crawl_runner

        async def _failing_crawl(*args, **kwargs):
            raise RuntimeError("scripted crawl failure (#513)")

        # #513: the crawl is stubbed at the runner's execute seam so the failure path
        # runs without real robots/DNS I/O -- the #513 flake was this I/O exceeding the window.
        monkeypatch.setattr(async_crawl_runner, "execute_crawl", _failing_crawl)
        from tests._api_harnesses import issue_agent_key
        from tests._app_factory import service_app

        _secret, _owner, headers = await issue_agent_key(service_app().state.caller_key_store)
        with caplog.at_level(logging.WARNING, logger="crawlutron.service.webhooks"):
            resp = await async_client.post(
                "/v1/crawl",
                json={"url": "http://example.com/", "webhook_url": "https://unreachable.invalid/"},
                headers=headers,
            )
        assert resp.status_code == 202, f"webhook_url accepts for background delivery, got {resp.status_code}"
        body = resp.json()
        assert body["status"] == "accepted", body
        assert body["webhook_url"] == "https://unreachable.invalid/", body

        # #513: await the runner task itself (the 202 body carries its request_id) --
        # the failure webhook posts inline inside it, so no dispatch race is possible.
        from crawlutron.service.job_lifecycle import tracked_task
        from crawlutron.service.webhooks import drain_webhook_deliveries

        def _delivery_failed() -> bool:
            return any(
                record.getMessage() == "webhook_delivery_failed"
                and "unreachable.invalid" in str(getattr(record, "url", ""))
                for record in caplog.records
            )

        runner = tracked_task(body["request_id"])
        assert runner is not None, "the 202's request_id must be a tracked runner task"
        done, pending = await asyncio.wait({runner}, timeout=30.0)
        assert not pending, "the webhook crawl runner wedged past 30s"
        await drain_webhook_deliveries()
        assert _delivery_failed(), "the failed webhook delivery was never recorded"

    async def test_map_endpoint_value_error(self, async_client):
        resp = await async_client.post("/v1/map", json={"url": "invalid"})
        assert resp.status_code == 422

    async def test_job_endpoints_not_found(self, async_client):
        resp = await async_client.get("/v1/jobs/nonexistent")
        assert resp.status_code == 404
        # Execution contract: control resolves the row first — a missing job is 404, not the (reversed) 501
        # refusal.
        resp = await async_client.post("/v1/jobs/nonexistent/control", json={"action": "cancel"})
        assert resp.status_code == 404
        resp = await async_client.delete("/v1/jobs/nonexistent")
        assert resp.status_code == 404


class TestLifespanContextManager:
    async def test_lifespan_is_handed_the_app_it_is_managing(self, monkeypatch):
        """The lifespan publishes onto the app it was given.

        The ``_lifespan(None)`` shape wrote the event to ``_app.state``, so
        ``None`` raised at startup; the decorator cannot see that."""
        from crawlutron_rest.main import app

        # The lifespan runs on the app the module holds; its teardown is the
        # heavy one, so it is neutralised here (#923), not destroying stores.
        stub_heavy_teardown(monkeypatch, close_stores=False)
        # The lifespan runs on the app the module holds; assert its presence so
        # the union-narrowing is explicit about which arm the test needs.
        assert app is not None, "the lifespan-set app is absent"
        async with app.router.lifespan_context(app):
            assert isinstance(app.state.shutdown_event, asyncio.Event)


class TestShutdownEventBelongsToOneLifespanRun:
    """The shutdown signal is minted per run, not once per process.

    A module-global event wired to ``app.state`` at import stayed signalled
    after the first run, so later crawls started cancelled."""

    async def test_a_second_lifespan_run_gets_a_live_shutdown_event(self, monkeypatch):
        stub_heavy_teardown(monkeypatch, close_stores=False)
        app = service_app()

        async with app.router.lifespan_context(app):
            first = app.state.shutdown_event
        assert first.is_set(), "precondition: leaving the lifespan must signal that run's event"

        async with app.router.lifespan_context(app):
            second = app.state.shutdown_event
            # Read the liveness inside the block. The teardown signals the event on the way out, so asserting
            # after the block would pass against a dead event for the wrong reason.
            second_is_live = not second.is_set()

        assert second is not first, "the lifespan reused the previous run's event object"
        assert second_is_live, (
            "the second lifespan run inherited the first run's shutdown signal, so every "
            "crawl it starts is cancelled before it does any work"
        )


class TestStoreShutdownClosesConnections:
    """#923: shutdown's store step closes the app's own stores and the cookie
    jar's shared store, idempotently."""

    def _app_with_cookie_jar(self, tmp_path):
        """A create_app app whose cookie jar is backed by the shared store."""
        import dataclasses

        from crawlutron.config.settings import CrawlerSettings
        from crawlutron.storage.coordination_cookies import SharedCookieStore
        from crawlutron.transport.cookie_jar import CookieJar

        settings = dataclasses.replace(
            CrawlerSettings.from_mapping(
                {
                    "CRAWLUTRON_CACHE_DIR": str(tmp_path),
                    "CRAWLUTRON_LOG_FILE": str(tmp_path / "crawlutron.log"),
                }
            ),
            cookie_persistence_enabled=True,
        )
        assert Path(settings.cache_dir).resolve() == tmp_path.resolve()
        from tests._app_factory import (
            assert_settings_point_at,
            checked_create_app,
            repo_artifact_snapshot,
        )

        assert_settings_point_at(settings, cache_dir=tmp_path, log_file=tmp_path / "crawlutron.log")
        before = repo_artifact_snapshot()
        app = checked_create_app(settings)
        assert repo_artifact_snapshot() == before, "cookie-jar app build touched repo cache/logs"
        # Mirror the production ``_load_cookie_jar`` store through public doors.
        app.state.cookie_jar = CookieJar(SharedCookieStore(str(app.state.job_store.db_path)))
        return app

    def _captured_stores(self, app):
        """The six create_app stores plus the cookie jar's shared store."""
        stores = {
            "job_store": app.state.job_store,
            "result_store": app.state.result_store,
            "spill_store": app.state.spill_store,
            "watch_store": app.state.watch_store,
            "caller_key_store": app.state.caller_key_store,
            "audit_store": app.state.audit_store,
        }
        stores["cookie_jar"] = app.state.cookie_jar.store
        return stores

    async def test_close_app_stores_closes_every_store_and_the_cookie_jar(self, tmp_path):
        """Shutdown closes the app's own stores even when state is the singleton's."""
        import sqlite3

        from crawlutron.service.store_shutdown import close_app_stores

        app = self._app_with_cookie_jar(tmp_path)
        stores = self._captured_stores(app)
        for store in stores.values():
            assert store is not None
            store._conn.execute("SELECT 1")

        await close_app_stores(app)

        for store in stores.values():
            with pytest.raises(sqlite3.ProgrammingError):
                store._conn.execute("SELECT 1")

    async def test_close_app_stores_is_idempotent(self, tmp_path):
        """A second close passes without error and leaves the stores closed."""
        import sqlite3

        from crawlutron.service.store_shutdown import close_app_stores

        app = self._app_with_cookie_jar(tmp_path)
        stores = self._captured_stores(app)

        await close_app_stores(app)
        await close_app_stores(app)

        for store in stores.values():
            assert store is not None
            with pytest.raises(sqlite3.ProgrammingError):
                store._conn.execute("SELECT 1")


class TestAShutdownStepFailureIsRedacted:
    """#1994: the raised error crosses uvicorn's lifespan handler unformatted, so it carries no
    credential; the redacted traceback goes to the log record instead."""

    async def test_a_failing_step_names_its_type_without_its_credential(self, caplog):
        """A step's URL credential never rides the RuntimeError uvicorn renders to stderr."""
        from crawlutron_rest import main as main_mod

        async def _explode() -> None:
            raise RuntimeError("https://u:hunter2@h/ then connection reset by peer")

        async def _fine() -> None:
            return None

        with caplog.at_level(logging.WARNING, logger="crawlutron_rest.main"):
            with pytest.raises(RuntimeError) as raised:
                await main_mod.run_shutdown_steps([("close_app_stores", _explode), ("browser_pool", _fine)])

        message = str(raised.value)
        assert "hunter2" not in message, message
        assert "close_app_stores" in message, message
        assert message.endswith("close_app_stores: RuntimeError"), message
        assert "connection reset" not in message, f"the exception's text must not ride the message: {message}"
        assert "Traceback (most recent call last)" not in message, message
        tracebacks = [record.traceback for record in caplog.records if hasattr(record, "traceback")]
        assert tracebacks, "the redacted traceback must reach the log record, not the raised error"
        assert "hunter2" not in tracebacks[0], tracebacks[0]
        assert "Traceback (most recent call last)" in tracebacks[0], tracebacks[0]
        assert "connection reset by peer" in tracebacks[0], "the detail belongs in the log record"

    async def test_a_clean_shutdown_raises_and_warns_nothing(self, caplog):
        """QUIET row: a step that succeeds is silent, so the fix cannot turn shutdown noisy."""
        from crawlutron_rest import main as main_mod

        async def _fine() -> None:
            return None

        with caplog.at_level(logging.WARNING, logger="crawlutron_rest.main"):
            await main_mod.run_shutdown_steps([("browser_pool", _fine)])
        assert not [record for record in caplog.records if "shutdown" in record.getMessage()]
