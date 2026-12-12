"""Nested-session harness for the end-to-end store-leak proofs (#1110).

Each proof runs a real pytest session against a planted module, so the leak
gates are shown wired end to end, not only unit-callable.
"""

from __future__ import annotations

import pathlib
import sqlite3
import sys
from collections.abc import Generator
from contextlib import contextmanager

from tests.chokepoint_paths import REPO_ROOT

LEAK_VERDICT = "sqlite3.Connection object(s) opened by this session were never closed"
PER_TEST_VERDICT = "sqlite3.Connection object(s) opened by"

PROBE_INI = "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\n"

#: Extends the real ``tests`` package's path with the plant, so ``_open_owner``
#: attributes the planted module exactly as it attributes a real tests module.
_PLANT_CONFTEST = (
    "import pathlib\nimport sys\n\n"
    "_HERE = pathlib.Path(__file__).parent\n"
    "sys.path.insert(0, str(_HERE))\n"
    "import tests\n\n"
    'tests.__path__.append(str(_HERE / "tests"))\n'
)

_APP_OWNED_LEFTOVER = (
    "import sqlite3\n\n"
    "from tests._store_leak_ledger import _APP_FACTORY_OWNER, _OWNERS, _SESSION_LEDGER\n\n"
    "_LEFTOVER = sqlite3.connect(':memory:')\n"
    "_SESSION_LEDGER[id(_LEFTOVER)] = _LEFTOVER\n"
    "_OWNERS[id(_LEFTOVER)] = _APP_FACTORY_OWNER\n\n\n"
    "def test_leftover_is_recovered():\n    assert _LEFTOVER\n"
)

_FIXTURE_LEAK = (
    "import sqlite3\n\n"
    "import pytest\n\n\n"
    "@pytest.fixture\n"
    "def leaking_store():\n"
    "    return sqlite3.connect(':memory:')\n\n\n"
    "def test_fixture_leak(leaking_store):\n    assert leaking_store\n"
)

_LEFTOVER_CONFTEST = (
    "import pytest\n\n"
    "@pytest.hookimpl(hookwrapper=True)\n"
    "def pytest_sessionfinish(session, exitstatus):\n"
    "    yield\n"
    "    import test_app_owned_leftover\n"
    "    from tests._store_leak_ledger import _SESSION_LEDGER\n\n"
    "    tracked = id(test_app_owned_leftover._LEFTOVER) in _SESSION_LEDGER\n"
    "    print(f'LEFTOVER-STILL-TRACKED={tracked}')\n"
)

_HELD_STORE_LEAK = (
    "import tempfile\n\n"
    "from tests._policy_factories import job_store\n\n"
    "_STORE = None\n\n\n"
    "def test_holds_the_store_open():\n"
    "    global _STORE\n"
    "    _STORE = job_store(tempfile.mkdtemp() + '/held.db')\n"
    "    assert _STORE is not None\n"
)

_NO_SWEEP_CONFTEST = (
    "import pytest\n\n"
    "@pytest.hookimpl(hookwrapper=True)\n"
    "def pytest_sessionfinish(session, exitstatus):\n"
    "    yield\n"
    "    workeroutput = getattr(session.config, 'workeroutput', None)\n"
    "    if workeroutput is not None:\n"
    "        workeroutput['leak_sweep'] = {'sweep_ran': False, 'tests_run': 1, 'red': 0}\n"
)

_DROP_RECORD_CONFTEST = (
    "import pytest\n\n"
    "@pytest.hookimpl(hookwrapper=True)\n"
    "def pytest_sessionfinish(session, exitstatus):\n"
    "    yield\n"
    "    workeroutput = getattr(session.config, 'workeroutput', None)\n"
    "    if workeroutput is not None:\n"
    "        workeroutput.pop('leak_sweep', None)\n"
)

_EXIT_WITH_HELD_STORE = (
    "import tempfile\n\n"
    "import pytest\n\n"
    "from tests._policy_factories import job_store\n\n"
    "_STORE = None\n\n\n"
    "def test_holds_then_exits():\n"
    "    global _STORE\n"
    "    _STORE = job_store(tempfile.mkdtemp() + '/held.db')\n"
    "    pytest.exit('planted early exit')\n"
)


_HELD_CONNECTION_PLUGIN = (
    "import sqlite3\n\n"
    "import pytest\n\n"
    "from tests._store_leak_ledger import _NO_OWNER\n"
    "from tests._store_leak_session import _seed_ledger\n\n\n"
    "@pytest.fixture(scope='session', autouse=True)\n"
    "def planted_holder():\n"
    "    conn = sqlite3.connect(':memory:')\n"
    "    _seed_ledger(conn, _NO_OWNER)\n"
    "    yield\n"
    "    conn.close()\n"
)


def planted_session_fixture(directory: pathlib.Path) -> pathlib.Path:
    """A plugin loaded before the suite conftest, holding one tracked connection."""
    plugin_dir = directory / "plant"
    plugin_dir.mkdir()
    (plugin_dir / "held_connection_plugin.py").write_text(_HELD_CONNECTION_PLUGIN, encoding="utf-8")
    return plugin_dir


def write_ini(directory: pathlib.Path) -> pathlib.Path:
    ini = directory / "probe.ini"
    ini.write_text(PROBE_INI, encoding="utf-8")
    return ini


def _seed_ledger(conn: sqlite3.Connection, owner, store_ref=None) -> None:
    """Track ``conn`` for the session with ``owner`` recorded, as a real open would."""
    from tests._store_leak_ledger import _LEDGER_LOCK, _OWNERS, _SESSION_LEDGER, _SITES, _STORE_REFS

    with _LEDGER_LOCK:
        _SESSION_LEDGER[id(conn)] = conn
        _SITES[id(conn)] = "planted leftover"
        _OWNERS[id(conn)] = owner
        if store_ref is not None:
            _STORE_REFS[id(conn)] = store_ref


def _forget_connection(conn: sqlite3.Connection) -> None:
    """Drop every ledger record of ``conn``: a closed connection leaves no trace."""
    from tests._store_leak_ledger import (
        _LEDGER_LOCK,
        _OWNERS,
        _SESSION_LEDGER,
        _SITES,
        _STORE_REFS,
    )

    with _LEDGER_LOCK:
        _SESSION_LEDGER.pop(id(conn), None)
        _SITES.pop(id(conn), None)
        _OWNERS.pop(id(conn), None)
        _STORE_REFS.pop(id(conn), None)


@contextmanager
def _isolated_session_ledger() -> Generator[None, None, None]:
    """Run one sweep against its own ledger window; the session's entries return after."""
    from tests._store_leak_ledger import _LEDGER_LOCK, _OWNERS, _SESSION_LEDGER, _SITES, _STORE_REFS

    with _LEDGER_LOCK:
        saved_connections = dict(_SESSION_LEDGER)
        saved_sites = dict(_SITES)
        saved_owners = dict(_OWNERS)
        saved_store_refs = dict(_STORE_REFS)
        _SESSION_LEDGER.clear()
        _SITES.clear()
        _OWNERS.clear()
        _STORE_REFS.clear()
    try:
        yield
    finally:
        with _LEDGER_LOCK:
            _SESSION_LEDGER.clear()
            _SESSION_LEDGER.update(saved_connections)
            _SITES.clear()
            _SITES.update(saved_sites)
            _OWNERS.clear()
            _OWNERS.update(saved_owners)
            _STORE_REFS.clear()
            _STORE_REFS.update(saved_store_refs)


def run_nested_session(
    module: pathlib.Path,
    ini: pathlib.Path,
    *extra: str,
    env: dict[str, str] | None = None,
    plugins: tuple[str, ...] = (),
) -> tuple[int, str]:
    """Run ``module`` in a fresh pytest session that loads the real suite conftest."""
    import os

    from tests._subprocess_helpers import run_cmd

    argv = [sys.executable, "-m", "pytest", str(module)]
    for name in plugins:
        argv.extend(("-p", name))
    argv.extend(("-p", "tests.conftest", "-c", str(ini), "-p", "no:cacheprovider", *extra, "-q"))
    proc = run_cmd(
        argv,
        cwd=REPO_ROOT,
        capture=True,
        env={**os.environ, **env} if env else None,
    )
    return proc.returncode, proc.stdout + proc.stderr


def planted_leak_module(directory: pathlib.Path) -> pathlib.Path:
    """A leaking test attributed under the real ``tests`` package, then a clean one.

    The trailing clean test matters: the session sweep tears down during the last
    item, and a teardown that already raised keeps its own failure.
    """
    package = directory / "tests"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    module = package / "test_planted_leak.py"
    body = "import sqlite3\n\n\ndef test_planted_leak():\n    conn = sqlite3.connect(':memory:')\n"
    tail = "\n\ndef test_after_the_leak():\n    assert True\n"
    module.write_text(body + "    assert conn\n" + tail, encoding="utf-8")
    (directory / "conftest.py").write_text(_PLANT_CONFTEST, encoding="utf-8")
    return module


def planted_fixture_leak_module(directory: pathlib.Path) -> pathlib.Path:
    """A module whose fixture opens a connection and never closes it.

    The open happens during setup, so a snapshot taken after setup cannot see it.
    """
    package = directory / "tests"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    module = package / "test_fixture_leak.py"
    module.write_text(_FIXTURE_LEAK, encoding="utf-8")
    (directory / "conftest.py").write_text(_PLANT_CONFTEST, encoding="utf-8")
    return module


def planted_app_owned_leftover(directory: pathlib.Path) -> pathlib.Path:
    """A module seeding an app-factory-owned leftover, plus the conftest that reports it."""
    module = directory / "test_app_owned_leftover.py"
    module.write_text(_APP_OWNED_LEFTOVER, encoding="utf-8")
    (directory / "conftest.py").write_text(_LEFTOVER_CONFTEST, encoding="utf-8")
    return module


def planted_held_store_module(directory: pathlib.Path) -> pathlib.Path:
    """A module holding one real store open for the whole session through a global."""
    package = directory / "tests"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    module = package / "test_held_store.py"
    module.write_text(_HELD_STORE_LEAK, encoding="utf-8")
    (directory / "conftest.py").write_text(_PLANT_CONFTEST, encoding="utf-8")
    return module


def planted_sweepless_session(directory: pathlib.Path) -> None:
    """A conftest publishing a record that claims tests ran without a sweep."""
    (directory / "conftest.py").write_text(_NO_SWEEP_CONFTEST, encoding="utf-8")


def planted_dropped_record(directory: pathlib.Path) -> None:
    """A conftest dropping the worker's published record before xdist sends it."""
    (directory / "conftest.py").write_text(_DROP_RECORD_CONFTEST, encoding="utf-8")


def planted_early_exit_module(directory: pathlib.Path) -> pathlib.Path:
    """A module holding a store open, then exiting the session mid-run."""
    package = directory / "tests"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    module = package / "test_held_then_exit.py"
    module.write_text(_EXIT_WITH_HELD_STORE, encoding="utf-8")
    (directory / "conftest.py").write_text(_PLANT_CONFTEST, encoding="utf-8")
    return module


__all__ = [
    "LEAK_VERDICT",
    "PER_TEST_VERDICT",
    "planted_app_owned_leftover",
    "planted_dropped_record",
    "planted_early_exit_module",
    "planted_fixture_leak_module",
    "planted_held_store_module",
    "planted_leak_module",
    "planted_session_fixture",
    "planted_sweepless_session",
    "run_nested_session",
    "write_ini",
]
