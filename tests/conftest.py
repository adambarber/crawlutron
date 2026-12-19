"""Shared pytest fixtures and path setup, putting the service root on ``sys.path``
once so ``app`` and ``tests.helpers`` resolve; the monorepo's ``shared/python`` is
no longer referenced -- the logging helper lives at :mod:`crawlutron.runtime.logging_config`.
"""

import asyncio
import logging
import os
import pkgutil
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import TextIO

import pytest

from tests._duration_store_guard import pytest_configure as pytest_configure
from tests._shard_selection import pytest_collection_modifyitems as pytest_collection_modifyitems
from tests._walk_primitives import member_import_names, prepend_member_roots
from tests.chokepoint_paths import REPO_ROOT

_TREE_ROOT = REPO_ROOT
prepend_member_roots(_TREE_ROOT, sys.path)


# The real PBKDF2 work factor, captured at import before the autouse clamp
# fixture can patch it: the floor pin reads this, not the live attribute.
_REAL_PBKDF2_ITERATIONS: int | None = None
try:
    from crawlutron.storage import caller_key_store as _caller_key_store

    _REAL_PBKDF2_ITERATIONS = _caller_key_store.PBKDF2_ITERATIONS
except ImportError:
    pass

# Fixtures live one-per-file in ``tests/fixtures/``: one legible contract each, never welded to a first user.
# The roster is the directory itself, so a new fixture module wires itself in and the two cannot drift.
_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
pytest_plugins = (
    *(
        f"tests.fixtures.{found.name}"
        for found in sorted(pkgutil.iter_modules([str(_FIXTURES_DIR)]), key=lambda module: module.name)
        if not found.name.startswith("_")
    ),
    "tests.network_guard",
    "tests._store_leak_hooks",
)

# The real asyncio.sleep, captured before any test module or fixture patch binds it.
_ORIGINAL_ASYNCIO_SLEEP = asyncio.sleep
_REAL_TIME_SLEEP = time.sleep

# The suite's stable sleep dispatcher, installed once and never uninstalled:
# a sibling's captured restore round-trips to THIS binding, never the fast sleep.
_SLEEP_MODE = {"fast": False}


async def _dispatched_asyncio_sleep(delay, *args, **kwargs):
    """Fast mode yields once (zeroed waits must still suspend); real mode passes through."""
    if _SLEEP_MODE["fast"]:
        del args, kwargs
        await _ORIGINAL_ASYNCIO_SLEEP(0)
        return
    await _ORIGINAL_ASYNCIO_SLEEP(delay)


def _dispatched_time_sleep(delay=None):
    """Fast mode is a no-op; real mode is the real time.sleep."""
    if not _SLEEP_MODE["fast"]:
        _REAL_TIME_SLEEP(delay if delay is not None else 0)


asyncio.sleep = _dispatched_asyncio_sleep
time.sleep = _dispatched_time_sleep


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # the repository root, which is now the service root

# Only the service root goes on sys.path, and only to make the import base explicit: `tests/__init__.py` makes
# this suite a package, so pytest's prepend import mode already puts the root there to import
if ROOT.exists() and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The ``crawlutron/safety/validation.py`` default for ``CRAWLUTRON_ALLOW_PRIVATE_TARGETS`` is ``False``
# (the secure default).
os.environ.setdefault("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")

# `crawlutron_rest.main` binds `DATABASE_PATH` from settings.cache_dir at import; every test gets the same
# process-wide `JobStore` built on it. (Not a CRAWLUTRON_CACHE_DIR default: a suite-scratch env face.)
_SCRATCH_CACHE_DIR = (
    Path(tempfile.gettempdir())
    / f"crawlutron-tests-{os.environ.get('PYTEST_XDIST_WORKER', 'master')}-{os.getpid()}"
)
_INHERITED_CACHE_DIR = os.environ.get("CRAWLUTRON_CACHE_DIR", "")


@pytest.fixture(autouse=True)
def _reset_settings_cache_per_test():
    """Install the test article per test, then restore the production store."""
    from tests._settings_reset import reset_settings_cache, restore_production_store

    reset_settings_cache()
    yield
    restore_production_store()


# (Suite plumbing, not a knob default: the gate reads the settings-home default, never this face.)
_INHERITED_IS_SUITE_SCRATCH = (
    _INHERITED_CACHE_DIR.startswith(f"{Path(tempfile.gettempdir())}{os.sep}")
    and "crawlutron-tests-" in _INHERITED_CACHE_DIR
)
if _INHERITED_IS_SUITE_SCRATCH:
    # A parent process in this suite exported its scratch dir. Derive our own.
    os.environ["CRAWLUTRON_CACHE_DIR"] = str(_SCRATCH_CACHE_DIR)
else:
    os.environ.setdefault("CRAWLUTRON_CACHE_DIR", str(_SCRATCH_CACHE_DIR))


def _foreign_module_origins(root: Path) -> list[tuple[str, Path]]:
    """Loaded member modules whose file lives outside the tree under test."""
    foreign = []
    for name in member_import_names(root):
        module = sys.modules.get(name)
        origin = getattr(module, "__file__", None)
        if origin and not Path(origin).resolve().is_relative_to(root):
            foreign.append((name, Path(origin).resolve()))
    return foreign


@pytest.fixture(scope="session", autouse=True)
def _the_suite_imports_its_own_tree():
    """Fail before any test body if a stale pth smuggled a sibling tree in (#1230)."""
    foreign = _foreign_module_origins(_TREE_ROOT)
    assert not foreign, "battery imported a tree other than the one under test: " + repr(foreign)


@pytest.fixture(scope="session", autouse=True)
def _repo_artifacts_unchanged_by_suite():
    """The suite must never create or modify checkout cache/ or logs/ artifacts."""
    from tests._app_factory import repo_artifact_snapshot

    before = repo_artifact_snapshot()
    yield
    assert repo_artifact_snapshot() == before, "suite wrote repo cache/ or logs/ artifacts"


@pytest.fixture(scope="session", autouse=True)
def _configure_git_identity_for_tests():
    """Set GIT_AUTHOR_*/GIT_COMMITTER_* for the whole suite so any test that runs git commit works in CI."""
    os.environ.setdefault("GIT_AUTHOR_NAME", "Crawlutron Test Suite")
    os.environ.setdefault("GIT_AUTHOR_EMAIL", "test@crawlutron.local")
    os.environ.setdefault("GIT_COMMITTER_NAME", "Crawlutron Test Suite")
    os.environ.setdefault("GIT_COMMITTER_EMAIL", "test@crawlutron.local")
    yield


@pytest.fixture(scope="session", autouse=True)
def _remove_test_cache_dir():
    """Delete this worker's scratch cache directory once the session is over.

    Guarded on identity: if the operator pointed CRAWLUTRON_CACHE_DIR
    somewhere real, that directory is not the suite's to delete."""
    yield
    if os.environ.get("CRAWLUTRON_CACHE_DIR") == str(_SCRATCH_CACHE_DIR):
        shutil.rmtree(_SCRATCH_CACHE_DIR, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def _enable_loopback_for_test_suite():
    """Enable private targets (loopback crawling) for the test session."""
    _INHERITED_ALLOW_PRIVATE = os.environ.get("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")
    os.environ["CRAWLUTRON_ALLOW_PRIVATE_TARGETS"] = "1"
    yield
    os.environ["CRAWLUTRON_ALLOW_PRIVATE_TARGETS"] = _INHERITED_ALLOW_PRIVATE


@pytest.fixture(autouse=True)
async def _retire_live_crawl_rows_between_tests():
    """Retire non-terminal crawl rows so no test inherits another's quota (#2258)."""
    from tests._async_harnesses import retire_non_terminal_rows

    yield
    await retire_non_terminal_rows()


# No test may leak env or cwd state; the snapshot is the contract (#840).
@pytest.fixture(autouse=True)
def _snapshot_env_and_cwd_per_test():
    """Restore ``os.environ`` and ``os.getcwd`` after every test."""
    env_snapshot = dict(os.environ)
    cwd_snapshot = os.getcwd()
    yield
    if os.getcwd() != cwd_snapshot:
        os.chdir(cwd_snapshot)
    for key in tuple(os.environ):
        if key not in env_snapshot:
            del os.environ[key]
    for key, value in env_snapshot.items():
        if os.environ.get(key) != value:
            os.environ[key] = value


# Per-xdist-worker paths: when running under pytest-xdist each worker gets its own log/cache files so parallel
# workers cannot clobber shared state.
_XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")
_WORKER_SUFFIX = f"-{_XDIST_WORKER}" if _XDIST_WORKER else ""
_TEST_TMP = tempfile.gettempdir()
os.environ.setdefault("CRAWLUTRON_LOG_FILE", f"{_TEST_TMP}/crawlutron_test{_WORKER_SUFFIX}.log")
os.environ["CRAWLUTRON_CACHE_TTL_SECONDS"] = os.environ.get("CRAWLUTRON_CACHE_TTL_SECONDS", "3600")
# Keep the opt-in content cache disabled during tests so fake-fetcher suites that serve different content for
# the same URL stay isolated.
os.environ["CRAWLUTRON_CONTENT_CACHE_ENABLED"] = os.environ.get("CRAWLUTRON_CONTENT_CACHE_ENABLED", "false")


# 435: zero-run xdist workers abort natively when teardown races the camoufox
# import graph's shutdown; unbuffered streams shrink that race.
try:
    # ``reconfigure`` exists only on TextIOWrapper, not every TextIO; the
    # except arm already tolerates both the attr and value gaps.
    stdout: TextIO = sys.stdout
    stderr: TextIO = sys.stderr
    if hasattr(stdout, "reconfigure") and hasattr(stderr, "reconfigure"):
        stdout.reconfigure(line_buffering=False, write_through=True)
        stderr.reconfigure(line_buffering=False, write_through=True)
    os.environ["PYTHONUNBUFFERED"] = "1"
except (AttributeError, ValueError):
    logging.getLogger(__name__).debug("stream reconfigure unavailable")


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_sessionfinish(session, exitstatus):
    """#435: the abort fires under the interpreter's exit-time flush.

    Wrapping the hook runs this flush AFTER session teardown (the core runner's
    own impl tears fixtures down), so the race window starts drained, not bet on.
    """
    del session, exitstatus
    try:
        return (yield)
    finally:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (ValueError, OSError):
                logging.getLogger(__name__).debug("final flush unavailable")


@pytest.fixture(autouse=True)
def clamp_pbkdf2_iterations(request, monkeypatch):
    """Hold caller-key hashing at a 1_000-iteration work factor in tests.

    The real 210k derivation is the dominant cost of every keyed-key test;
    the real path is covered by the ``real_pbkdf2``-marked test."""
    if request.node.get_closest_marker("real_pbkdf2"):
        yield
        return
    from crawlutron.storage import caller_key_store

    original = caller_key_store.PBKDF2_ITERATIONS
    caller_key_store.PBKDF2_ITERATIONS = 1_000
    yield
    caller_key_store.PBKDF2_ITERATIONS = original


def real_pbkdf2_iterations() -> int:
    """The unclamped work factor as captured at conftest import."""
    import tests.conftest as conftest

    assert conftest._REAL_PBKDF2_ITERATIONS is not None
    return conftest._REAL_PBKDF2_ITERATIONS


@pytest.fixture(autouse=True)
def fast_sleeps(request):
    """Zero ``time.sleep``/``asyncio.sleep`` unless the test opts out; timing-true tests
    carry ``real_sleeps``. Zeroing a wait is a speed choice, never a synchronization one:
    a happens-before edge is stated with the ``tests/_clocks`` hand-offs.
    """
    _SLEEP_MODE["fast"] = not request.node.get_closest_marker("real_sleeps")
    yield
    _SLEEP_MODE["fast"] = False


@pytest.fixture(autouse=True)
def stub_robots_fetch(request, monkeypatch):
    """No external robots.txt fetch in tests: the decode default is the door."""
    if request.node.get_closest_marker("real_cffi"):
        return
    import crawlutron.transport.fetchers as fetchers_module
    import crawlutron.transport.robots as robots_module

    real_decode = robots_module.default_fetch_and_decode

    def _loopback(url: object) -> bool:
        host = str(getattr(url, "host", "") or "").lower()
        return host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")

    async def _no_external_robots(fetcher, url, headers, timeout_seconds):
        # Doubles and loopback fetches are the caller's own wire: pass through.
        # An external production-fetcher name gets RFC 9309's no-answer: disallow.
        if fetcher is not fetchers_module.default_http_fetcher or _loopback(url):
            return await real_decode(fetcher, url, headers, timeout_seconds)
        return None, None

    # Line-level door: the decode default is bound exactly when the caller
    # supplied none, so this intercepts every real-dial path; seam stubs pass.
    monkeypatch.setattr(robots_module, "default_fetch_and_decode", _no_external_robots)


@pytest.fixture(autouse=True)
def stub_cffi_fetcher(request, monkeypatch):
    """Replace the real curl_cffi TLS-impersonation fetcher in tests.

    Stream-mode curl_cffi busy-spins the GIL under fast_sleeps; real cffi
    runs only in subprocess-isolated and ``real_cffi``-marked tests."""
    if request.node.get_closest_marker("real_cffi"):
        return
    import crawlutron.transport.fetchers as fetchers_module

    async def _stub_cffi_fetcher(url, headers, timeout_seconds, max_content_length=0):
        raise ConnectionError("curl_cffi stubbed in tests (mark test with real_cffi to opt in)")

    monkeypatch.setattr(fetchers_module, "impersonating_fetcher", lambda: _stub_cffi_fetcher)


@pytest.fixture(autouse=True, scope="session")
def _cleanup_extraction_executors():
    """Shutdown the document extraction process pool at end of test session.

    The doc pool no longer exists (extraction now runs through
    ``crawlutron_extract``), so there is nothing to tear down.
    """
    yield


@pytest.fixture(autouse=True)
def _document_pool_per_test(monkeypatch):
    """Each test that touched the document pool used to get a fresh one.

    The doc pool no longer exists, so this is a no-op shim kept for any
    fixture ordering that still references it.
    """
    yield


@pytest.fixture
def base_policy():
    """Fresh minimal crawl policy; tests may mutate their copy freely."""
    from tests._policy_factories import make_base_policy

    return make_base_policy()


@pytest.fixture
def job_store(tmp_path):
    """JobStore backed by a per-test SQLite db under ``tmp_path``."""
    from crawlutron.storage.safe_db import allow_on_loop
    from tests._job_harnesses import make_job_store

    store = make_job_store(str(tmp_path))
    with allow_on_loop():
        yield store
    store.close()


def _clear_global_http_state() -> None:
    """Reset every per-test process-state owner through the one seam (#621).

    Dead-loop-bound pooled clients leak sockets, cookies and cache state across
    tests; the close is loop-aware (drop for GC) to avoid running a second loop."""
    import asyncio

    from crawlutron.runtime import process_state
    from tests._app_factory import service_app

    process_state.reset_all_process_state(per_test_only=True)
    from crawlutron.safety.egress_context import configure_app

    configure_app()
    # The real app's shutdown event is module-global and shared by every ASGI test.
    service_app().state.shutdown_event = asyncio.Event()


_MODULE_GLOBAL_RESETS = (_clear_global_http_state,)


@pytest.fixture(autouse=True)
async def _reset_pooled_sockets_on_the_live_loop():
    """Release the pooled HTTP clients while the test's loop still runs: the pooled client is loop-bound, and
    a reset after pytest-asyncio closed the loop leaves its transports "closing" forever -- the unraisable
    __del__ flake family. The sync reset stays the safety net; pure unit tests skip the loop-bound drain.
    """
    from crawlutron.transport import pooled_clients

    pooled = pooled_clients.http_singleton()
    pooled.reset_clients_built_flag()
    yield
    if pooled.clients_were_built():
        from crawlutron.runtime import process_state

        process_state.reset_all_process_state(per_test_only=True)
        await pooled_clients.drain_pending_client_closes()


@pytest.fixture(autouse=True)
def _reset_module_globals():
    """Clear every process-global the production code shares, around each test."""
    for reset in _MODULE_GLOBAL_RESETS:
        reset()
    yield
    for reset in _MODULE_GLOBAL_RESETS:
        reset()


# NOTE: there is deliberately no autouse extraction-process-pool reset here.


@pytest.fixture(autouse=True)
async def owned_job_runtime():
    """Hand every test the job runtime, and take it back at the end: the task registry and shutdown event are
    module-global, so a crawl from one test stayed visible to the next. When no job task was started, the
    loop-bound shutdown is a no-op.
    """
    from crawlutron.runtime import process_state
    from crawlutron.service import job_runner
    from tests._app_factory import service_app

    app = service_app()
    if app is not None:
        app.state.shutdown_event = asyncio.Event()
    yield
    job_runner.reset_execute_crawl()
    if process_state.owner_has_state("crawlutron.service.job_lifecycle"):
        await job_runner.shutdown_job_runner()


@pytest.fixture(autouse=True)
def _every_store_connection_a_test_opens_it_closes(monkeypatch, request):
    """Track every sqlite3.connect the test performs (#838): a leaked store connection finalizes at a
    GC-chosen moment under Python 3.14, raising ResourceWarning inside whichever test is running. The
    ledger holds STRONG references so nothing finalizes mid-run; the session-finish sweep is exact.
    """
    import tests._store_leak_ledger as ledger_mod
    from tests._store_leak_ledger import (
        _LEDGER,
        _LEDGER_LOCK,
        _tracking_connect,
    )

    with _LEDGER_LOCK:
        _LEDGER.clear()
    monkeypatch.setattr(sqlite3, "connect", _tracking_connect)
    ledger_mod._CURRENT_TEST = request.node.nodeid
    yield
    ledger_mod._CURRENT_TEST = "?"
    with _LEDGER_LOCK:
        _LEDGER.clear()


def close_module_app_stores() -> None:
    """Close app-owned connections before the leak sweep (#1110).

    Anything _module_app opened through a second door is closed from the ledger,
    matched on its recorded owner function -- never a line number or path prefix."""
    import asyncio

    from crawlutron.service.store_shutdown import close_app_stores
    from tests._app_factory import service_app
    from tests._lifespan_doubles import take_booted_apps
    from tests._store_leak_ledger import close_app_factory_connections

    apps = take_booted_apps()
    try:
        apps.append(service_app())
    except (AssertionError, ImportError):
        # The module app is unavailable, but the apps already booted are still ours to close.
        pass
    for app in apps:
        if app is not None:
            asyncio.run(close_app_stores(app))
    close_app_factory_connections()


def assert_no_live_session_connections() -> None:
    """The session's own gate (#838): every connection the suite opened is closed."""
    from tests._store_leak_ledger import open_at_teardown

    verdict = open_at_teardown()
    assert not verdict.red, verdict.message()
