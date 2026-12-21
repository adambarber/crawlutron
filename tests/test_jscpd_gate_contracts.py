"""Refusal and exact-output contracts for the sealed jscpd gate."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import _jscpd_pair_resolution as res
from scripts import executables as ex
from scripts import jscpd_gate as gate
from tests._jscpd_gate_helpers import _args_for, _clone_tree, _duplicate, _stub_report


def _five_import_lines() -> str:
    return "".join(f"from crawlutron.models import module_{index}\n" for index in range(5))


def _write_clone_side(tmp_path: Path, name: str, body: str) -> None:
    path = tmp_path / "tests" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _write_hook_config(tmp_path: Path, hooks: list[tuple[str, str]]) -> Path:
    lines = ["repos:", "  - repo: local", "    hooks:"]
    for hook_id, entry in hooks:
        lines.extend((f"      - id: {hook_id}", f"        entry: {json.dumps(entry)}"))
    path = tmp_path / "config.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_import_only_pair_prints_exact_lines_and_no_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mutants: M1 remove filter, M2 remove exemption detail, M4 raw lines use refused."""
    imports = _five_import_lines()
    duplicate = _clone_tree(tmp_path, monkeypatch, imports, imports)
    _stub_report(monkeypatch, [duplicate])
    assert gate._run(_args_for()) == 0
    captured = capsys.readouterr()
    detail = "jscpd all: import-only duplicate exempted: tests/alpha.py:1-5 vs tests/beta.py:1-5"
    declared = [
        f"jscpd all: declared exemption {glob} -- {reason}"
        for glob, (reason, _minimum) in res.IGNORE_RULES.items()
    ]
    summary = (
        "jscpd all: 0 clones allowed at 2 lines/30 tokens, 1 raw duplicate(s), "
        "0 refused duplicate(s), 1 import-only pair exempted (5 lines), "
        "5 raw duplicated lines, 0 refused duplicated lines of 2000 (200 sources)"
    )
    assert captured.out.splitlines() == [detail, *declared, summary]
    assert captured.err == ""


def test_the_scan_stub_never_resolves_jscpd_from_ambient_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mutant: dropping the res.require_repo_tool stub sends resolution to PATH and crashes."""
    imports = _five_import_lines()
    duplicate = _clone_tree(tmp_path, monkeypatch, imports, imports)
    commands = _stub_report(monkeypatch, [duplicate])
    monkeypatch.setattr(ex.shutil, "which", lambda name: None)
    assert gate._run(_args_for()) == 0
    assert commands[0][0] == str(tmp_path / ".venv" / "bin" / "jscpd")
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "1 import-only pair exempted (5 lines)" in captured.out


def _classify_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, *, end: int = 3) -> bool:
    _write_clone_side(tmp_path, "alpha.py", body)
    _write_clone_side(tmp_path, "beta.py", body)
    monkeypatch.setattr(res, "SERVICE_ROOT", tmp_path)
    return res.is_import_only(_duplicate("tests/alpha.py", "tests/beta.py", start=1, end=end), "all")


def test_blank_and_comment_only_clone_is_not_import_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutant: deleting the no-import-line guard admits a blank/comment-only clone."""
    assert _classify_pair(tmp_path, monkeypatch, "\n# only a comment\n\n") is False


def test_import_plus_blank_and_comment_lines_is_import_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutant: dropping blank/comment allowance refuses a mixed import block."""
    body = "# header\n\nfrom crawlutron.models import caller\n"
    assert _classify_pair(tmp_path, monkeypatch, body) is True


def test_an_out_of_range_clone_is_not_import_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutant: removing the range guard crashes or admits an out-of-file clone."""
    assert _classify_pair(tmp_path, monkeypatch, _five_import_lines(), end=9) is False


def _configured_floor_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hooks: list[tuple[str, str]]
) -> str:
    config = _write_hook_config(tmp_path, hooks)
    monkeypatch.setattr(res, "PRECOMMIT_CONFIG_PATH", config)
    with pytest.raises(ValueError) as exc:
        gate.configured_floor()
    return str(exc.value)


@pytest.mark.parametrize(
    ("hooks", "count"),
    [([], 0), ([("jscpd", "gate"), ("jscpd", "gate")], 2)],
    ids=["zero", "two"],
)
def test_configured_floor_refuses_wrong_hook_counts_exactly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hooks: list[tuple[str, str]],
    count: int,
) -> None:
    """Mutant: dropping the single-hook guard reads the first of zero or two hooks."""
    refusal = _configured_floor_refusal(tmp_path, monkeypatch, hooks)
    assert refusal == f"expected exactly one jscpd hook to read a floor from, found {count}"


@pytest.mark.parametrize(
    "entry",
    [
        "python -m scripts.jscpd_gate all --min-lines 2 --min-tokens 30 --threshold 0",
        "python -m scripts.jscpd_gate all --min-lines=2 --min-tokens=30 --threshold=0",
        "python -m scripts.jscpd_gate all --min-lines 2 --min-tokens=30 --threshold 0",
    ],
    ids=["space", "equals", "mixed"],
)
def test_configured_floor_reads_space_and_equals_forms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """Mutant: dropping the equals-token branch leaves --flag=value unreadable."""
    config = _write_hook_config(tmp_path, [("jscpd", entry)])
    monkeypatch.setattr(res, "PRECOMMIT_CONFIG_PATH", config)
    assert gate.configured_floor() == (2, 30, 0.0)


@pytest.mark.parametrize(
    ("entry", "flag"),
    [
        ("python -m scripts.jscpd_gate all --min-lines 2 --min-tokens 30 --threshold", "threshold"),
        ("python -m scripts.jscpd_gate all --min-lines= --min-tokens 30 --threshold 0", "min-lines"),
    ],
    ids=["trailing-flag", "empty-equals"],
)
def test_configured_floor_refuses_flag_without_value_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str, flag: str
) -> None:
    """Mutant: dropping the missing-value guard lets int('') or IndexError escape."""
    refusal = _configured_floor_refusal(tmp_path, monkeypatch, [("jscpd", entry)])
    assert refusal == f"the jscpd hook entry declares no value for --{flag}, so the floor is unreadable"


def test_a_negative_threshold_refuses_a_clean_scan_with_exact_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mutant: dropping the threshold refusal passes a negative threshold clean scan."""
    _stub_report(monkeypatch, [])
    assert gate._run(_args_for(threshold=-1.0)) == 1
    captured = capsys.readouterr()
    assert captured.err == "jscpd all: 0.000000% duplicated exceeds -1.000000%\n"
    assert captured.out == ""


def test_test_tree_source_count_counts_real_python_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutant: returning a constant or counting non-Python files moves this exact count."""
    tests_dir = tmp_path / "tests"
    (tests_dir / "nested").mkdir(parents=True)
    (tests_dir / "alpha.py").write_text("A = 1\n", encoding="utf-8")
    (tests_dir / "nested" / "beta.py").write_text("B = 1\n", encoding="utf-8")
    (tests_dir / "notes.txt").write_text("not python\n", encoding="utf-8")
    monkeypatch.setattr(gate, "SERVICE_ROOT", tmp_path)
    assert gate._test_tree_source_count() == 2


def test_the_program_entry_refuses_an_invalid_profile_with_exit_two() -> None:
    """Mutant: deleting the __main__ guard leaves an invalid profile exiting zero."""
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.jscpd_gate",
            "invalid",
            "--min-lines",
            "2",
            "--min-tokens",
            "30",
            "--threshold",
            "0",
        ],
        cwd=gate.SERVICE_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert "usage:" in completed.stderr
    assert "invalid choice: 'invalid'" in completed.stderr
