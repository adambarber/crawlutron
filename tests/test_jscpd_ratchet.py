"""The sealed duplication gate: zero clones allowed, floor fixed, thin scans refused."""

from __future__ import annotations

import importlib.util

from scripts import jscpd_gate as gate
from tests._jscpd_gate_helpers import _args, _duplicate, _stub_report


def test_the_floor_is_unchanged() -> None:
    """The floor never moves to make the number fall."""
    min_lines, min_tokens, threshold = gate.configured_floor()
    assert (min_lines, min_tokens, threshold) == (2, 30, 0)


def test_the_sealed_gate_has_no_ledger_or_budget_door() -> None:
    """The zero clone allowance is unconditional: no ledger file, module, or loader remains."""
    assert importlib.util.find_spec("scripts._jscpd_ratchet") is None
    assert not (gate.SERVICE_ROOT / "scripts" / "_jscpd_ratchet.json").exists()
    assert not hasattr(gate, "_load_ledger")


def test_a_clean_scan_reports_zero_clones(monkeypatch, capsys) -> None:
    """A clean scan passes and prints the zero-clone verdict."""
    _stub_report(monkeypatch, [])
    assert gate._run(_args()) == 0
    out = capsys.readouterr().out
    assert "0 clones allowed" in out
    assert "0 duplicate(s)" in out


def test_a_new_test_code_duplicate_is_named_with_both_files(monkeypatch, capsys) -> None:
    """RED row: a fresh 2-line/30-token block in test code names the pair."""
    duplicate = _duplicate("tests/alpha.py", "tests/beta.py", fragment="brand new clone")
    _stub_report(monkeypatch, [duplicate])

    assert gate._run(_args()) == 1
    error = capsys.readouterr().err
    assert "[test] duplicate:" in error
    assert "tests/alpha.py" in error
    assert "tests/beta.py" in error


def test_a_scan_that_does_not_cover_the_test_tree_is_not_a_clean_run(monkeypatch, capsys) -> None:
    """MUST DISTINGUISH: the same 200 sources are quiet at a floor of 200 and red at 5000."""
    _stub_report(monkeypatch, [], sources=200)
    monkeypatch.setattr(gate, "_test_tree_source_count", lambda: 200)

    assert gate._run(_args()) == 0

    monkeypatch.setattr(gate, "_test_tree_source_count", lambda: 5000)
    assert gate._run(_args()) == 1
    assert "did not cover the test tree" in capsys.readouterr().err
