"""The create_app factory owns store construction, logging and lifespan (#A1)."""

import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI

from crawlutron.config.settings import CrawlerSettings
from tests._app_factory import (
    assert_settings_point_at,
    close_fresh_app,
    repo_artifact_snapshot,
)
from tests.chokepoint_paths import REPO_ROOT


def _app_connections(app: FastAPI) -> list[sqlite3.Connection]:
    """Every sqlite connection the app's state holds, the tracker's included."""
    connections: list[sqlite3.Connection] = []
    for value in vars(app.state)["_state"].values():
        for owner in (value, getattr(getattr(value, "_coord", None), "_store", None)):
            conn = getattr(owner, "_conn", None)
            if isinstance(conn, sqlite3.Connection) and conn not in connections:
                connections.append(conn)
    assert connections, "the app's state held no sqlite connection to measure"
    return connections


async def _served_db_path(settings: CrawlerSettings | None = None) -> Path:
    """Serve a fresh app and return its resolved job-store path."""
    from tests._app_factory import serve_fresh_app

    async with serve_fresh_app(settings) as (app, _):
        return Path(app.state.job_store.db_path).resolve()


def test_create_app_returns_a_wired_app():
    from crawlutron_rest.main import create_app

    app = create_app()
    try:
        assert isinstance(app, FastAPI)
        assert app.state.crawler_settings is not None
        assert app.state.job_store is not None
        assert app.state.result_store is not None
        assert app.state.watch_store is not None
        assert app.state.caller_key_store is not None
        assert not hasattr(app.state, "key_admin_token"), "ONE home: the settings object (#666)"
        assert app.router.lifespan_context is not None
    finally:
        close_fresh_app(app)


async def test_served_fresh_app_closes_every_store_it_opened():
    """The fresh-app door releases its sqlite handles without a lifespan run."""
    from tests._app_factory import serve_fresh_app

    async with serve_fresh_app() as (app, _):
        stores = (
            app.state.job_store,
            app.state.result_store,
            app.state.spill_store,
            app.state.watch_store,
            app.state.caller_key_store,
            app.state.audit_store,
        )
        connections = [store._conn for store in stores]

    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


def test_close_fresh_app_closes_every_connection_a_build_opened():
    """The sync door closes every connection create_app opened, tracker included."""
    from tests._app_factory import fresh_app

    app = fresh_app()
    connections = _app_connections(app)
    close_fresh_app(app)
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


def test_create_app_accepts_settings(tmp_path):
    from crawlutron_rest.main import create_app

    before = repo_artifact_snapshot()
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_CACHE_DIR": str(tmp_path / "cache"),
            "CRAWLUTRON_LOG_FILE": str(tmp_path / "crawlutron.log"),
            "CRAWLUTRON_KEY_ADMIN_TOKEN": "secret",
        }
    )
    app = create_app(settings)
    try:
        assert app.state.crawler_settings is settings
        assert app.state.crawler_settings.key_admin_token == "secret"
        db_path = app.state.job_store.db_path.resolve()
        assert db_path == (tmp_path / "cache" / "crawler.db").resolve()
        assert_settings_point_at(settings, cache_dir=tmp_path / "cache", log_file=tmp_path / "crawlutron.log")
    finally:
        close_fresh_app(app)
    assert repo_artifact_snapshot() == before, "create_app settings test touched repo cache/logs"


def test_repo_artifact_snapshot_stamps_existing_artifact(tmp_path, monkeypatch):
    """Kills the snapshot branch mutant: an existing repo artifact must carry its stat stamp."""
    import tests._app_factory as app_factory

    repo = tmp_path / "repo"
    (repo / "cache").mkdir(parents=True)
    database = repo / "cache" / "crawler.db"
    database.write_bytes(b"db")
    monkeypatch.setattr(app_factory, "REPO_ROOT", repo)
    info = database.stat()
    assert repo_artifact_snapshot() == ((True, info.st_mtime_ns, info.st_size), (False, 0, 0))


async def test_serve_fresh_app_refuses_empty_mapping_defaults(monkeypatch):
    """Kills the no-guard mutant: cache_dir './cache' relative to the repo is refused."""
    from tests._app_factory import serve_fresh_app

    monkeypatch.chdir(REPO_ROOT)
    with pytest.raises(ValueError) as caught:
        async with serve_fresh_app(CrawlerSettings.from_mapping({})):
            pass
    message = str(caught.value)
    assert "cache_dir" in message
    assert "inside the repository" in message


async def test_serve_fresh_app_refuses_repo_relative_log_file(monkeypatch, tmp_path):
    """Kills a cache-only guard mutant: default './logs/crawlutron.jsonl' is also refused."""
    from tests._app_factory import serve_fresh_app

    monkeypatch.chdir(REPO_ROOT)
    settings = CrawlerSettings(cache_dir=str(tmp_path))
    with pytest.raises(ValueError) as caught:
        async with serve_fresh_app(settings):
            pass
    message = str(caught.value)
    assert "log_file" in message
    assert "inside the repository" in message


async def test_serve_fresh_app_refuses_cache_inside_repo_even_under_temp(tmp_path, monkeypatch):
    """Kills the missing-repo-check mutant: temp containment alone must not admit repo paths."""
    import tests._app_factory as app_factory

    repo = tmp_path / "repo"
    (repo / "cache").mkdir(parents=True)
    monkeypatch.setattr(app_factory, "REPO_ROOT", repo)
    settings = CrawlerSettings(cache_dir=str(repo / "cache"), log_file=str(tmp_path / "ok.log"))
    with pytest.raises(ValueError) as caught:
        async with app_factory.serve_fresh_app(settings):
            pass
    assert "inside the repository" in str(caught.value)


async def test_serve_fresh_app_refuses_cache_outside_scratch_roots(tmp_path, monkeypatch):
    """Kills the scratch-root check mutant: a non-temp path outside scratch is refused."""
    from tests._app_factory import serve_fresh_app

    outside = Path(tempfile.gettempdir()).resolve().parent / "crawlutron-outside-scratch-cache"
    settings = CrawlerSettings(cache_dir=str(outside), log_file=str(tmp_path / "ok.log"))
    with pytest.raises(ValueError) as caught:
        async with serve_fresh_app(settings):
            pass
    message = str(caught.value)
    assert "cache_dir" in message
    assert "outside the suite scratch roots" in message


async def test_serve_fresh_app_accepts_tmp_path_settings_without_env(tmp_path, monkeypatch):
    """Quiet half: tmp_path cache/log accepted even when the scratch env face is absent."""
    monkeypatch.delenv("CRAWLUTRON_CACHE_DIR", raising=False)
    monkeypatch.delenv("CRAWLUTRON_LOG_FILE", raising=False)
    settings = CrawlerSettings(cache_dir=str(tmp_path / "cache"), log_file=str(tmp_path / "crawlutron.log"))
    assert_settings_point_at(settings, cache_dir=tmp_path / "cache", log_file=tmp_path / "crawlutron.log")
    assert await _served_db_path(settings) == (tmp_path / "cache" / "crawler.db").resolve()


async def test_serve_fresh_app_accepts_env_set_scratch_paths(tmp_path, monkeypatch):
    """Quiet half: env-set cache/log scratch defaults are not falsely refused."""
    monkeypatch.setenv("CRAWLUTRON_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("CRAWLUTRON_LOG_FILE", str(tmp_path / "crawlutron.log"))
    assert await _served_db_path() == (tmp_path / "cache" / "crawler.db").resolve()


def test_fresh_app_refuses_repo_relative_env_log_file(tmp_path, monkeypatch):
    """Kills the fresh_app no-guard mutant: env log_file under repo is refused."""
    from tests._app_factory import fresh_app

    monkeypatch.setenv("CRAWLUTRON_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("CRAWLUTRON_LOG_FILE", str(REPO_ROOT / "logs" / "crawlutron.jsonl"))
    with pytest.raises(ValueError) as caught:
        fresh_app()
    message = str(caught.value)
    assert "log_file" in message
    assert "inside the repository" in message


def test_wired_app_accepts_tmp_path_settings(monkeypatch, tmp_path):
    """Quiet half: wired_app's tmp_path cache is accepted and its store stays there."""
    from tests._app_factory import wired_app

    app = wired_app(monkeypatch, tmp_path)
    try:
        assert Path(app.state.crawler_settings.cache_dir).resolve() == tmp_path.resolve()
        assert Path(app.state.crawler_settings.log_file).resolve() == (tmp_path / "crawlutron.log").resolve()
        assert Path(app.state.job_store.db_path).resolve() == (tmp_path / "crawler.db").resolve()
    finally:
        close_fresh_app(app)


def test_import_configures_nothing(tmp_path):
    """Importing crawlutron_rest.main is side-effect free: no database file appears in
    the working directory and no service logging handler is installed."""
    import os

    import crawlutron_rest.main
    from tests._walk_primitives import member_src_roots

    # Pin THIS tree so the probe observes the factory under test, not another worktree:
    # every workspace member root is derived from the manifest, never hand-listed.
    rest_root = Path(crawlutron_rest.main.__file__).resolve().parents[1]
    tree_root = rest_root.parents[2]
    probe = (
        "import logging, os, sys\n"
        "import crawlutron_rest.main\n"
        "made = sorted(set(os.listdir('.')) - {'__pycache__'})\n"
        "db = [p for p in os.listdir('cache') if p.endswith('.db')] if os.path.isdir('cache') else []\n"
        "handlers = [type(h).__name__ for h in logging.getLogger().handlers]\n"
        "assert crawlutron_rest.main.__file__ == sys.argv[1], crawlutron_rest.main.__file__\n"
        "print('MADE', made)\n"
        "print('DBS', db)\n"
        "print('HANDLERS', handlers)\n"
    )
    env = {
        k: v
        for k, v in {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(str(root) for root in member_src_roots(tree_root)),
        }.items()
        if not k.startswith("CRAWLUTRON_")
    }
    result = subprocess.run(
        [sys.executable, "-c", probe, str(crawlutron_rest.main.__file__)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
        env=env,
    )
    lines = dict(line.split(" ", 1) for line in result.stdout.splitlines())
    assert lines["MADE"] == "[]", f"import created filesystem entries: {lines['MADE']}"
    assert lines["DBS"] == "[]", "import created a database file"
    assert "StreamHandler" not in lines["HANDLERS"], lines["HANDLERS"]


def test_module_app_is_lazy_but_available():
    """`crawlutron_rest.main.app` still resolves (ASGI discovery, tests) and is a real app."""
    import crawlutron_rest.main as main_mod

    app = main_mod.app
    assert isinstance(app, FastAPI)
    assert main_mod.app is app, "module-level app must be built once, not per access"
