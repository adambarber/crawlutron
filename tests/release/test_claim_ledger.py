"""Mechanical claim ledger tests over real scratch git repositories."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.git_files import run_git
from tests.release._claim_ledger import (
    CommandSummary,
    base_sha,
    diff_rows,
    file_facts,
    head_sha,
    parse_numstat,
    ratchet_facts,
    render_claim_ledger,
)
from tests.release._scratch_repo import commit, head_commit, stand_up, write


def _repo(tmp_path: Path) -> tuple[Path, str]:
    """Two commits: base carries old.txt; head adds ratchet files, edits, and deletes."""
    root = stand_up(tmp_path / "repo")
    write(root / "old.txt", "gone next commit\n")
    commit(root, "base with old file")
    base = head_commit(root)
    run_git("branch", "main", root=root)
    write(root / "scripts/_jscpd_ratchet.py", "RATCHET_CEILING = 3\n")
    write(
        root / "scripts/_jscpd_ratchet.json",
        json.dumps({"count": 3, "clones": {"a": 1, "b": 2}}) + "\n",
    )
    write(root / "packages/one/pyproject.toml", '[project]\nname = "one"\nversion = "9.0.0"\n')
    (root / "old.txt").unlink()
    commit(root, "head change")
    return root, base


def test_diff_numstat_file_facts_sha256_lines_and_ratchet_are_derived(tmp_path: Path) -> None:
    """Kills mutant: hard-coding a ceiling/figure or measuring the worktree not head."""
    root, base = _repo(tmp_path)
    head = head_sha(root)
    assert len(head) == 40 and head == head_commit(root)
    assert base_sha(root, "main") == base
    rows = diff_rows(root, base, head)
    assert [(row.path, row.added, row.deleted) for row in rows] == [
        ("old.txt", 0, 1),
        ("packages/one/pyproject.toml", 1, 1),
        ("scripts/_jscpd_ratchet.json", 1, 0),
        ("scripts/_jscpd_ratchet.py", 1, 0),
    ]
    facts = {fact.path: fact for fact in file_facts(root, base, head)}
    pyproject = facts["packages/one/pyproject.toml"]
    assert pyproject.sha256 == hashlib.sha256(b'[project]\nname = "one"\nversion = "9.0.0"\n').hexdigest()
    assert pyproject.lines == 3
    assert facts["old.txt"].sha256 is None and facts["old.txt"].lines is None
    ratchet = ratchet_facts(root, head)
    assert (ratchet.ceiling, ratchet.ledger_sum, ratchet.declared) == (3, 3, 3)


def test_render_claim_ledger_formats_exact_head_base_files_and_final_commands(tmp_path: Path) -> None:
    """Kills mutant: hand-copied ledger tables drifting from derived head facts."""
    root, base = _repo(tmp_path)
    head = head_sha(root)
    commands = [
        CommandSummary(
            ".venv/bin/python -m scripts.jscpd_gate all",
            "jscpd all: 0 undeclared pairs at 2 lines/30 tokens, 3 declared residual clone(s) "
            "within the 3 ceiling | note",
        )
    ]
    ledger = render_claim_ledger(root, "main", commands)
    assert ledger.startswith(f"### Mechanical claim ledger (`{head}` vs `main` at `{base}`)\n")
    assert f"- head: `{head}`\n" in ledger
    assert f"- base: `{base}` (main merge-base)\n" in ledger
    assert "- diff: 4 file(s), +3 -2\n" in ledger
    assert "- jscpd ratchet: ceiling 3, ledger sum 3, declared 3\n" in ledger
    assert "| `old.txt` | 0 | 1 | `-` | - |\n" in ledger
    assert "| `scripts/_jscpd_ratchet.py` | 1 | 0 | `" in ledger
    assert "| `.venv/bin/python -m scripts.jscpd_gate all` | `jscpd all: 0 undeclared pairs" in ledger
    assert " \\| note` |" in ledger


def test_parse_numstat_handles_binary_and_rejects_malformed_rows() -> None:
    """Kills mutant: crashing on binary counts or silently skipping malformed lines."""
    rows = parse_numstat("-\t-\tasset.bin\n\n2\t0\tb.py\n1\t3\ta.py\n")
    assert [(row.path, row.added, row.deleted) for row in rows] == [
        ("a.py", 1, 3),
        ("asset.bin", None, None),
        ("b.py", 2, 0),
    ]
    assert parse_numstat("") == ()
    with pytest.raises(ValueError, match="malformed numstat row"):
        parse_numstat("broken row\n")


def test_missing_base_ref_and_missing_ratchet_fail_closed_named(tmp_path: Path) -> None:
    """Kills mutant: rendering a ledger with an unresolved base or absent ratchet."""
    root, _base = _repo(tmp_path)
    with pytest.raises(ValueError) as raised:
        base_sha(root, "missing-ref")
    assert str(raised.value) == "cannot resolve merge-base of HEAD and missing-ref"
    bare = stand_up(tmp_path / "bare")
    with pytest.raises(ValueError, match="does not carry the jscpd ratchet files"):
        ratchet_facts(bare, head_sha(bare))


def test_ratchet_parser_refuses_missing_constant_malformed_json_and_count_drift(tmp_path: Path) -> None:
    """Kills mutant: accepting a non-integer ceiling, malformed ledger, or sum mismatch."""
    root = stand_up(tmp_path / "r1")
    write(root / "scripts/_jscpd_ratchet.py", "OTHER = 4\n")
    write(root / "scripts/_jscpd_ratchet.json", '{"count": 0, "clones": {}}\n')
    commit(root, "bad ceiling")
    with pytest.raises(ValueError, match="declares no integer RATCHET_CEILING"):
        ratchet_facts(root, head_sha(root))

    root2 = stand_up(tmp_path / "r2")
    write(root2 / "scripts/_jscpd_ratchet.py", "RATCHET_CEILING: int = 2\n")
    write(root2 / "scripts/_jscpd_ratchet.json", "[]\n")
    commit(root2, "bad ledger")
    with pytest.raises(ValueError, match="is not an object"):
        ratchet_facts(root2, head_sha(root2))

    root3 = stand_up(tmp_path / "r3")
    write(root3 / "scripts/_jscpd_ratchet.py", "RATCHET_CEILING = 2\n")
    write(root3 / "scripts/_jscpd_ratchet.json", '{"count": 2, "clones": {"a": 1}}\n')
    commit(root3, "drift")
    with pytest.raises(ValueError, match="declared count disagrees"):
        ratchet_facts(root3, head_sha(root3))

    root4 = stand_up(tmp_path / "r4")
    write(root4 / "scripts/_jscpd_ratchet.py", "RATCHET_CEILING = 2\n")
    write(root4 / "scripts/_jscpd_ratchet.json", '{"count": "x", "clones": {}}\n')
    commit(root4, "malformed")
    with pytest.raises(ValueError, match="malformed clones/count"):
        ratchet_facts(root4, head_sha(root4))


def test_command_summary_requires_non_empty_command_and_summary(tmp_path: Path) -> None:
    """Kills mutant: pasting blank command evidence into the PR claim ledger."""
    root, _base = _repo(tmp_path)
    with pytest.raises(ValueError, match="non-empty command and summary"):
        render_claim_ledger(root, "main", [CommandSummary("", "summary")])
    with pytest.raises(ValueError, match="non-empty command and summary"):
        render_claim_ledger(root, "main", [CommandSummary("cmd", "  ")])
