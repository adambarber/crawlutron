"""The create_app factory owns store construction, logging and lifespan (#A1)."""

import ast
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI

from crawlutron.config.settings import CrawlerSettings
from tests import _app_factory as app_factory
from tests._app_factory import close_fresh_app
from tests.chokepoint_paths import REPO_ROOT, TESTS_DIR
from tests.chokepoint_walks import resolved_call_name, trees_under


def _direct_create_app_calls(tree: ast.Module) -> list[int]:
    """Line numbers of resolved create_app(...) calls; dynamic getattr names are out of scope."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = resolved_call_name(tree, node)
        if name == "crawlutron_rest.main.create_app" or name.rsplit(".", 1)[-1] == "create_app":
            lines.add(node.lineno)
    return sorted(lines)


def test_no_direct_create_app_calls_outside_app_factory() -> None:
    """Zero resolved create_app calls in tests/; planted matrix pins aliases/rebindings/getattr.

    Finite AST scope: imports, local rebindings and literal getattr names resolve;
    computed getattr names (input()-derived) stay opaque by design.
    """
    app_factory_path = TESTS_DIR / "_app_factory.py"
    offenders = [
        f"{path.relative_to(TESTS_DIR).as_posix()}:{line}"
        for path, tree in trees_under(TESTS_DIR)
        if path != app_factory_path
        for line in _direct_create_app_calls(tree)
    ]
    assert offenders == [], f"direct create_app call outside tests/_app_factory.py: {offenders}"
    planted = {
        "direct-from-import": ("from crawlutron_rest.main import create_app\ncreate_app()\n", [2]),
        "import-as": ("from crawlutron_rest.main import create_app as ca\nca()\n", [2]),
        "module-alias": ("import crawlutron_rest.main as m\nm.create_app()\n", [2]),
        "from-import-module": ("from crawlutron_rest import main\nmain.create_app()\n", [2]),
        "dotted-module": ("import crawlutron_rest.main\ncrawlutron_rest.main.create_app()\n", [2]),
        "rebind-plain": (
            "from crawlutron_rest.main import create_app\nmake = create_app\nmake()\n",
            [3],
        ),
        "rebind-aliased": (
            "from crawlutron_rest.main import create_app as ca\nmake = ca\nmake()\n",
            [3],
        ),
        "literal-getattr": (
            'from crawlutron_rest import main\ngetattr(main, "create_app")()\n',
            [2],
        ),
        "bare-local-create_app": ("def probe():\n    create_app()\n", [2]),
        "unrelated-call": ("def probe():\n    other()\n", []),
    }
    missed = [
        label
        for label, (source, expected) in planted.items()
        if _direct_create_app_calls(ast.parse(source)) != expected
    ]
    assert missed == [], f"detector missed planted shapes: {missed}"
    dynamic = ast.parse("from crawlutron_rest import main\nname = input()\ngetattr(main, name)()\n")
    assert _direct_create_app_calls(dynamic) == [], "computed getattr unexpectedly resolved"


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
    app = app_factory.checked_create_app()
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
    before = app_factory.repo_artifact_snapshot()
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_CACHE_DIR": str(tmp_path / "cache"),
            "CRAWLUTRON_LOG_FILE": str(tmp_path / "crawlutron.log"),
            "CRAWLUTRON_KEY_ADMIN_TOKEN": "secret",
        }
    )
    app = app_factory.checked_create_app(settings)
    try:
        assert app.state.crawler_settings is settings
        assert app.state.crawler_settings.key_admin_token == "secret"
        db_path = app.state.job_store.db_path.resolve()
        assert db_path == (tmp_path / "cache" / "crawler.db").resolve()
        app_factory.assert_settings_point_at(
            settings, cache_dir=tmp_path / "cache", log_file=tmp_path / "crawlutron.log"
        )
    finally:
        close_fresh_app(app)
    assert app_factory.repo_artifact_snapshot() == before, "create_app settings test touched repo cache/logs"


def test_repo_artifact_snapshot_tracks_preexisting_and_new_files(tmp_path, monkeypatch):
    """Kills snapshot mutants: pre-existing dirs/files are stamped and new files show."""
    repo = tmp_path / "repo"
    cache = repo / "cache"
    logs = repo / "logs"
    cache.mkdir(parents=True)
    logs.mkdir()
    database = cache / "crawler.db"
    database.write_bytes(b"db")
    log = logs / "crawlutron.jsonl"
    log.write_text("old\n", encoding="utf-8")
    monkeypatch.setattr(app_factory, "REPO_ROOT", repo)
    before = app_factory.repo_artifact_snapshot()
    assert [row[0] for row in before] == ["cache", "cache/crawler.db", "logs", "logs/crawlutron.jsonl"]
    assert all(row[1] for row in before)
    added = logs / "new.log"
    added.write_text("new\n", encoding="utf-8")
    after = app_factory.repo_artifact_snapshot()
    assert [row[0] for row in after] == [
        "cache",
        "cache/crawler.db",
        "logs",
        "logs/crawlutron.jsonl",
        "logs/new.log",
    ]
    assert after != before
    monkeypatch.setattr(app_factory, "REPO_ROOT", repo / "unused")
    assert app_factory.repo_artifact_snapshot() == (("cache", False, 0, 0), ("logs", False, 0, 0))


async def _serve_refusal(settings: CrawlerSettings) -> str:
    """Serve fresh settings expected to be refused and return the exact message."""
    with pytest.raises(ValueError) as caught:
        async with app_factory.serve_fresh_app(settings):
            pass
    return str(caught.value)


async def test_serve_fresh_app_refuses_empty_mapping_defaults(monkeypatch):
    """Kills the no-guard and message-detail mutants: exact refusal for './cache'."""
    monkeypatch.chdir(REPO_ROOT)
    message = await _serve_refusal(CrawlerSettings.from_mapping({}))
    target = (REPO_ROOT / "cache").resolve()
    expected = (
        f"serve_fresh_app: cache_dir {target} resolves inside the repository {REPO_ROOT.resolve()}; "
        "use tmp_path or the suite scratch dir"
    )
    assert message == expected


async def test_serve_fresh_app_refuses_repo_relative_log_file(monkeypatch, tmp_path):
    """Kills a cache-only guard mutant: exact refusal for default './logs/crawlutron.jsonl'."""
    monkeypatch.chdir(REPO_ROOT)
    message = await _serve_refusal(CrawlerSettings(cache_dir=str(tmp_path)))
    target = (REPO_ROOT / "logs" / "crawlutron.jsonl").resolve()
    expected = (
        f"serve_fresh_app: log_file {target} resolves inside the repository {REPO_ROOT.resolve()}; "
        "use tmp_path or the suite scratch dir"
    )
    assert message == expected


async def test_serve_fresh_app_refuses_cache_inside_repo_even_under_temp(tmp_path, monkeypatch):
    """Kills the missing-repo-check mutant: temp containment alone must not admit repo paths."""
    repo = tmp_path / "repo"
    (repo / "cache").mkdir(parents=True)
    monkeypatch.setattr(app_factory, "REPO_ROOT", repo)
    settings = CrawlerSettings(cache_dir=str(repo / "cache"), log_file=str(tmp_path / "ok.log"))
    message = await _serve_refusal(settings)
    target = (repo / "cache").resolve()
    expected = (
        f"serve_fresh_app: cache_dir {target} resolves inside the repository {repo.resolve()}; "
        "use tmp_path or the suite scratch dir"
    )
    assert message == expected


async def test_serve_fresh_app_refuses_cache_outside_scratch_roots(tmp_path, monkeypatch):
    """Kills the scratch-root and message-detail mutants: exact refusal names allowed roots."""
    outside = Path(tempfile.gettempdir()).resolve().parent / "crawlutron-outside-scratch-cache"
    settings = CrawlerSettings(cache_dir=str(outside), log_file=str(tmp_path / "ok.log"))
    message = await _serve_refusal(settings)
    allowed = ", ".join(str(root) for root in app_factory.suite_scratch_roots())
    expected = (
        f"serve_fresh_app: cache_dir {outside.resolve()} resolves outside the suite scratch roots "
        f"({allowed}); use tmp_path or the suite scratch dir"
    )
    assert message == expected


async def test_serve_fresh_app_accepts_tmp_path_settings_without_env(tmp_path, monkeypatch):
    """Quiet half: tmp_path cache/log accepted even when the scratch env face is absent."""
    monkeypatch.delenv("CRAWLUTRON_CACHE_DIR", raising=False)
    monkeypatch.delenv("CRAWLUTRON_LOG_FILE", raising=False)
    settings = CrawlerSettings(cache_dir=str(tmp_path / "cache"), log_file=str(tmp_path / "crawlutron.log"))
    app_factory.assert_settings_point_at(
        settings, cache_dir=tmp_path / "cache", log_file=tmp_path / "crawlutron.log"
    )
    assert await _served_db_path(settings) == (tmp_path / "cache" / "crawler.db").resolve()


async def test_serve_fresh_app_accepts_env_set_scratch_paths(tmp_path, monkeypatch):
    """Quiet half: env-set cache/log scratch defaults are not falsely refused."""
    monkeypatch.setenv("CRAWLUTRON_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("CRAWLUTRON_LOG_FILE", str(tmp_path / "crawlutron.log"))
    assert await _served_db_path() == (tmp_path / "cache" / "crawler.db").resolve()


def test_fresh_app_refuses_repo_relative_env_log_file(tmp_path, monkeypatch):
    """Kills the fresh_app no-guard and message mutants with the exact refusal."""
    monkeypatch.setenv("CRAWLUTRON_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("CRAWLUTRON_LOG_FILE", str(REPO_ROOT / "logs" / "crawlutron.jsonl"))
    with pytest.raises(ValueError) as caught:
        app_factory.fresh_app()
    target = (REPO_ROOT / "logs" / "crawlutron.jsonl").resolve()
    expected = (
        f"fresh_app: log_file {target} resolves inside the repository {REPO_ROOT.resolve()}; "
        "use tmp_path or the suite scratch dir"
    )
    assert str(caught.value) == expected


def test_checked_create_app_refuses_empty_mapping(monkeypatch):
    """Kills the checked_create_app guard-skip mutant with the exact create_app refusal."""
    monkeypatch.chdir(REPO_ROOT)
    with pytest.raises(ValueError) as caught:
        app_factory.checked_create_app(CrawlerSettings.from_mapping({}))
    target = (REPO_ROOT / "cache").resolve()
    expected = (
        f"create_app: cache_dir {target} resolves inside the repository {REPO_ROOT.resolve()}; "
        "use tmp_path or the suite scratch dir"
    )
    assert str(caught.value) == expected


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
