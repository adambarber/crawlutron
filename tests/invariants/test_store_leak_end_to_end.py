"""Nested-session proofs for the store-leak gates (#1110).

Each test runs a real pytest session against a planted module, so the gates
are shown wired end to end; the ledger units live beside their door.
"""

from __future__ import annotations

import os
import re

from tests._store_leak_session import (
    LEAK_VERDICT,
    planted_app_owned_leftover,
    planted_dropped_record,
    planted_early_exit_module,
    planted_fixture_leak_module,
    planted_held_store_module,
    planted_leak_module,
    planted_session_fixture,
    planted_sweepless_session,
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
    """Under xdist the clean module stays green; the master names the leak's site."""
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
    assert "red leak buckets reported by" in output, output
    assert "test_leaky_module.py::test_leaky" in output, output
    assert "ERROR at teardown" not in output, output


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


def test_a_clean_worker_verdict_keeps_the_master_quiet(tmp_path):
    """QUIET: every worker reports zero red, so the master's aggregate passes.

    Kills M2 (the workeroutput write deleted): with no record the master reds.
    """
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 0, output
    assert "WORKER_NO_VERDICT" not in output, output


def test_a_held_store_leak_reds_serial_and_parallel_naming_the_owner(tmp_path):
    """RED: a store held open by a live owner is OWNED_OPEN in serial and under -n 2."""
    module = planted_held_store_module(tmp_path)
    for extra in (("-n", "0"), ("-n", "2")):
        code, output = run_nested_session(module, write_ini(tmp_path), *extra)
        assert code == 1, (extra, output)
        assert "OWNED_OPEN" in output, (extra, output)


def test_a_worker_that_ran_tests_without_a_sweep_reds_the_master_aggregate(tmp_path):
    """The master reads records: a worker with tests but no sweep is WORKER_NO_VERDICT."""
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    planted_sweepless_session(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "WORKER_NO_VERDICT" in output, output


def test_an_early_exit_still_reports_its_red_verdict(tmp_path):
    """A session that exits mid-run still publishes its red record.

    Kills the mutant that asserts the sweep verdict in the fixture: its raise
    aborts the publish hook, so the master reads no verdict where the truth is red.
    """
    module = planted_early_exit_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "WORKER_NO_VERDICT" not in output, output
    assert "OWNED_OPEN/UNCLOSED_AFTER_FINALIZE" in output, output


def test_a_dropped_worker_record_reds_the_master_as_no_verdict(tmp_path):
    """The missing-record branch is wired end to end, not only unit-callable."""
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    planted_dropped_record(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "WORKER_NO_VERDICT" in output, output


def test_a_session_fixture_torn_down_after_the_sweep_is_not_a_leak(tmp_path):
    """The sweep reads the ledger after every session fixture finalizer.

    Kills the definition-ordered fixture shape: it tore down before a holding fixture.
    """
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    plugin_dir = planted_session_fixture(tmp_path)
    pythonpath = f"{plugin_dir}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"
    code, output = run_nested_session(
        module,
        write_ini(tmp_path),
        env={"PYTHONPATH": pythonpath},
        plugins=("held_connection_plugin",),
    )
    assert code == 0, output
    assert LEAK_VERDICT not in output, output
