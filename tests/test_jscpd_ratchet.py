"""The sealed duplication gate: zero clones allowed, floor fixed, thin scans refused."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from scripts import _jscpd_pair_resolution as res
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


def _assert_named_duplicate(monkeypatch, capsys, duplicate) -> None:
    """RED: a clone is refused and names both files."""
    _stub_report(monkeypatch, [duplicate])
    assert gate._run(_args()) == 1
    error = capsys.readouterr().err
    assert "[test] duplicate:" in error
    assert duplicate["firstFile"]["name"] in error
    assert duplicate["secondFile"]["name"] in error


def test_a_new_test_code_duplicate_is_named_with_both_files(monkeypatch, capsys) -> None:
    """RED row: a fresh 2-line/30-token block in test code names the pair."""
    duplicate = _duplicate("tests/alpha.py", "tests/beta.py", fragment="brand new clone")
    _assert_named_duplicate(monkeypatch, capsys, duplicate)


def test_a_scan_that_does_not_cover_the_test_tree_is_not_a_clean_run(monkeypatch, capsys) -> None:
    """MUST DISTINGUISH: the same 200 sources are quiet at a floor of 200 and red at 5000."""
    _stub_report(monkeypatch, [], sources=200)
    monkeypatch.setattr(gate, "_test_tree_source_count", lambda: 200)

    assert gate._run(_args()) == 0

    monkeypatch.setattr(gate, "_test_tree_source_count", lambda: 5000)
    assert gate._run(_args()) == 1
    assert "did not cover the test tree" in capsys.readouterr().err


def _clone_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str, second: str):
    (tmp_path / "tests").mkdir(exist_ok=True)
    for name, body in (("alpha.py", first), ("beta.py", second)):
        (tmp_path / "tests" / name).write_text(body, encoding="utf-8")
    monkeypatch.setattr(res, "SERVICE_ROOT", tmp_path)
    monkeypatch.setattr(gate, "SERVICE_ROOT", tmp_path)
    lines = len(first.splitlines())
    return _duplicate("tests/alpha.py", "tests/beta.py", fragment="imports", start=1, end=lines)


def test_an_import_only_duplicate_is_exempt_and_a_code_line_still_reds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """QUIET import-only pair; RED the pair with one code line; removing the filter reds the quiet side."""
    imports = "from crawlutron.models import caller\nfrom crawlutron.service import auth\n"
    _stub_report(monkeypatch, [_clone_tree(tmp_path, monkeypatch, imports, imports)])
    assert gate._run(_args()) == 0

    mixed = imports + "VALUE = 1\n"
    _assert_named_duplicate(monkeypatch, capsys, _clone_tree(tmp_path, monkeypatch, mixed, mixed))


def test_both_sides_must_be_import_only_for_the_exemption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QUIET needs BOTH sides import-only; one import-only side and one code side still reds."""
    imports = "from crawlutron.models import caller\nfrom crawlutron.service import auth\n"
    mixed = "from crawlutron.models import caller\nVALUE = 1\n"
    duplicate = _clone_tree(tmp_path, monkeypatch, imports, mixed)
    assert res.is_import_only(duplicate, "all") is False
    _stub_report(monkeypatch, [duplicate])
    assert gate._run(_args()) == 1


def test_a_malformed_clone_source_fails_the_import_classifier_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MALFORMED: an unparseable clone slice raises a named refusal, never a quiet pass."""
    malformed = "from crawlutron.models import (\n"
    duplicate = _clone_tree(tmp_path, monkeypatch, malformed, malformed)
    with pytest.raises(ValueError, match="cannot classify clone tests/alpha.py:1-1"):
        res.is_import_only(duplicate, "all")
    _stub_report(monkeypatch, [duplicate])
    with pytest.raises(ValueError, match="cannot classify clone"):
        gate._run(_args())
