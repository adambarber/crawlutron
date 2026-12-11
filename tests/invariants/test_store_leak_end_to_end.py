"""Nested-session proofs for the store-leak gates (#1110).

Each test runs a real pytest session against a planted module, so the gates
are shown wired end to end; the ledger units live beside their door.
"""

from __future__ import annotations

import re

from tests._store_leak_session import (
    LEAK_VERDICT,
    planted_app_owned_leftover,
    planted_fixture_leak_module,
    planted_leak_module,
    run_nested_session,
    write_ini,
)


def test_a_fixture_that_leaks_reds_the_per_test_check_naming_it(tmp_path):
    """Setup-order pin: a fixture's open must be inside the snapshot's window.

    A snapshot taken after setup misses it, so the per-test gate stays quiet and only the
    session sweep names the leak."""
    module = planted_fixture_leak_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 1, output
    assert re.search(r"opened by \S+::test_fixture_leak were never closed", output), output


def test_a_leak_reds_the_session_sweep_fixture_at_teardown(tmp_path):
    """The pin the fixture lacked: a planted leak reds at TEARDOWN, naming the nodeid.

    Kills the mutant that deletes ``assert_no_live_session_connections()`` from
    ``_per_worker_leak_sweep`` (or neuters the fixture): no assertion, no error.
    """
    module = planted_leak_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 1, output
    assert LEAK_VERDICT in output, output
    assert "test_planted_leak.py::test_planted_leak" in output, output


def test_a_leak_reds_the_per_test_check_naming_its_own_test(tmp_path):
    """Walk-past: the per-test gate names the leaking test, before the session sweep.

    Kills the mutant that deletes the per-test check: the plant then passes its own
    test and reds only at session teardown (``test_a_leak_reds_the_session_sweep...``).
    """
    module = planted_leak_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 1, output
    assert re.search(r"opened by \S+::test_planted_leak were never closed", output), output
    assert LEAK_VERDICT in output, output


def test_a_sibling_workers_leak_is_attributed_to_its_own_nodeid(tmp_path):
    """Under xdist the clean module stays green; the leak reds on the worker that ran it."""
    (tmp_path / "test_leaky_module.py").write_text(
        "import sqlite3\n\n\ndef test_leaky():\n    conn = sqlite3.connect(':memory:')\n    assert conn\n",
        encoding="utf-8",
    )
    (tmp_path / "test_clean_module.py").write_text(
        "import sqlite3\n\n\ndef test_clean():\n    sqlite3.connect(':memory:').close()\n",
        encoding="utf-8",
    )
    code, output = run_nested_session(tmp_path, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "ERROR at teardown of test_leaky" in output, output
    assert LEAK_VERDICT in output, output
    assert "test_leaky_module.py::test_leaky" in output, output
    assert output.count("ERROR at teardown") == 1, output


def test_the_sweep_is_quiet_when_the_planted_connection_is_closed_first(tmp_path):
    """Distinguishes leak-present from fixture-not-executed: a closed connection stays green."""
    module = tmp_path / "test_planted_leak.py"
    module.write_text(
        "import sqlite3\n\n\ndef test_planted_leak():\n"
        "    conn = sqlite3.connect(':memory:')\n    conn.close()\n    assert conn\n",
        encoding="utf-8",
    )
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 0, output
    assert LEAK_VERDICT not in output, output


def test_the_sweep_runs_and_recovers_the_app_factorys_leftover(tmp_path):
    """Only a running sweep recovers the leftover: sessionfinish reads the ledger after it.

    The old shape passed under the mutant that deletes the sweep fixture, because a
    run that never asserts exits 0. The marker is a value only the close produces.
    """
    module = planted_app_owned_leftover(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 0, output
    assert "LEFTOVER-STILL-TRACKED=False" in output, output
