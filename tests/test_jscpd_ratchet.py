"""The counted residual: the ledger accounts for every clone the test tree still holds.

A new test-code clone is named with both files, a stale entry is named, and a scan too
small to cover the test tree is never read as a clean one.
"""

from __future__ import annotations

import json

import pytest

from scripts import _jscpd_pair_resolution as res
from scripts import _jscpd_ratchet as ratchet
from scripts import jscpd_gate as gate
from tests._jscpd_gate_helpers import _args, _duplicate, _stub_report


def test_the_floor_is_unchanged_and_the_ledger_sits_at_its_ceiling() -> None:
    """The floor never moves to make the number fall, and the ledger is exactly its pin."""
    min_lines, min_tokens, threshold = gate.configured_floor()
    assert (min_lines, min_tokens, threshold) == (2, 30, 0)
    assert sum(ratchet.load_ledger().values()) == ratchet.RATCHET_CEILING, (
        "the ledger must equal its ceiling: raising it is a deliberate edit a reviewer sees, "
        "and a lower one means a deduplication landed without deleting the entries it retired"
    )


def test_a_declared_residual_is_the_only_clone_the_gate_allows(monkeypatch, capsys) -> None:
    duplicate = _duplicate("tests/alpha.py", "tests/beta.py", fragment="accepted residual")
    _stub_report(monkeypatch, [duplicate])
    pair = res._pair_for(duplicate, "all")
    key = ratchet.clone_key(pair[0][0], pair[1][0], "accepted residual")
    monkeypatch.setattr(gate, "_load_ledger", lambda: {key: 1})

    assert gate._run(_args()) == 0
    out = capsys.readouterr().out
    assert "0 undeclared pairs" in out
    assert "1 declared residual clone(s)" in out


def test_a_new_test_code_duplicate_is_named_with_both_files(monkeypatch, capsys) -> None:
    """RED row: a fresh 2-line/30-token block in test code names the pair."""
    duplicate = _duplicate("tests/alpha.py", "tests/beta.py", fragment="brand new clone")
    _stub_report(monkeypatch, [duplicate])

    assert gate._run(_args()) == 1
    error = capsys.readouterr().err
    assert "[test] duplicate:" in error
    assert "tests/alpha.py" in error
    assert "tests/beta.py" in error


def test_a_ledger_entry_that_stopped_reproducing_is_named(monkeypatch, capsys) -> None:
    """RED row: a deduplicated clone whose entry survives would silently re-widen."""
    retired = "tests/gone.py | tests/gone_two.py | 0123456789abcdef"
    _stub_report(monkeypatch, [], ledger={retired: 1})

    assert gate._run(_args()) == 1
    error = capsys.readouterr().err
    assert "no longer reproduces" in error
    assert retired in error


def test_a_ledger_above_its_ceiling_is_refused_before_it_accounts_for_anything(monkeypatch, capsys) -> None:
    over = {
        f"tests/over{index}.py | tests/over{index}b.py | 0": 1 for index in range(ratchet.RATCHET_CEILING + 1)
    }
    _stub_report(monkeypatch, [], ledger=over)

    assert gate._run(_args()) == 1
    assert f"above its {ratchet.RATCHET_CEILING} ceiling" in capsys.readouterr().err


def test_a_scan_that_does_not_cover_the_test_tree_is_not_a_clean_run(monkeypatch, capsys) -> None:
    """MUST DISTINGUISH: the same 200 sources are quiet at a floor of 200 and red at 5000."""
    _stub_report(monkeypatch, [], sources=200)
    monkeypatch.setattr(gate, "_test_tree_source_count", lambda: 200)

    assert gate._run(_args()) == 0

    monkeypatch.setattr(gate, "_test_tree_source_count", lambda: 5000)
    assert gate._run(_args()) == 1
    assert "did not cover the test tree" in capsys.readouterr().err


def test_a_ledger_whose_count_disagrees_with_its_rows_is_refused(tmp_path) -> None:
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps({"count": 2, "clones": {"a": 1}}), encoding="utf-8")

    with pytest.raises(ValueError, match="must agree"):
        ratchet.load_ledger(path)
