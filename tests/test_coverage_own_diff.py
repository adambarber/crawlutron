"""Real-repository and real-coverage-data rows for the own-code diff guard."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path
from typing import TypedDict, Unpack

import pytest

from scripts import coverage_own_diff
from scripts.git_files import run_git
from tests._coverage_contract import run_coverage_probe
from tests.chokepoint_paths import REPO_ROOT

SUCCESS_ONE = "own-diff coverage: 1 touched own-code file(s), 1 changed line(s), 0 uncovered\n"
SUCCESS_ZERO = "own-diff coverage: 0 touched own-code file(s), 0 changed line(s), 0 uncovered\n"
SCOPE_REFUSAL = "own-diff coverage: utils/mod.py: touched own-code file is outside the coverage scope\n"


def _git(root: Path, *args: str) -> bytes:
    output = run_git(*args, root=root)
    assert output is not None, f"git {' '.join(args)} failed in {root}"
    return output


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _apply_files(root: Path, files: dict[str, str | None]) -> None:
    for relative, content in files.items():
        if content is None:
            (root / relative).unlink()
        else:
            _write(root / relative, content)


def _commit(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(
        root,
        "-c",
        "user.name=Own Diff",
        "-c",
        "user.email=own-diff@example.invalid",
        "commit",
        "-q",
        "-m",
        message,
    )
    return _git(root, "rev-parse", "HEAD").decode("utf-8").strip()


class _StandUpOptions(TypedDict, total=False):
    """Optional repository stand-up inputs shared by both fixture helpers."""

    base_utils: str
    head_utils: str | None
    base_scripts: str
    head_scripts: str | None
    base_extra: dict[str, str | None] | None
    head_extra: dict[str, str | None] | None
    relative_files: bool


def _stand_up(base_dir: Path, **options: Unpack[_StandUpOptions]) -> tuple[Path, str]:
    base_utils = options.get("base_utils", "VALUE = 1\n")
    head_utils = options.get("head_utils")
    base_scripts = options.get("base_scripts", "VALUE = 1\n")
    head_scripts = options.get("head_scripts")
    base_extra = options.get("base_extra")
    head_extra = options.get("head_extra")
    relative_files = options.get("relative_files", True)
    root = base_dir / "repo"
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "config", "gc.auto", "0")
    relative = "true" if relative_files else "false"
    _write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n\n'
        f"[tool.coverage.run]\nrelative_files = {relative}\n",
    )
    _write(
        root / "packages/core/pyproject.toml",
        '[project]\nname = "sample-core"\nversion = "0.1.0"\n',
    )
    _write(root / "packages/core/mod.py", "VALUE = 1\n")
    _write(root / "utils/__init__.py", "")
    _write(root / "utils/mod.py", base_utils)
    _write(root / "scripts/__init__.py", "")
    _write(root / "scripts/mod.py", base_scripts)
    _apply_files(root, base_extra or {})
    base = _commit(root, "base")
    if head_utils is not None:
        _write(root / "utils/mod.py", head_utils)
    if head_scripts is not None:
        _write(root / "scripts/mod.py", head_scripts)
    _apply_files(root, head_extra or {})
    _commit(root, "head")
    return root, base


def _prepared_repo(
    base_dir: Path,
    *,
    imports: tuple[str, ...],
    data_file: Path | None = None,
    path_insert: Path | None = None,
    **options: Unpack[_StandUpOptions],
) -> tuple[Path, str]:
    root, base = _stand_up(base_dir, **options)
    data = data_file if data_file is not None else root / coverage_own_diff.DATA_FILE
    lines = ["import sys\n"]
    if path_insert is not None:
        lines.append(f"sys.path.insert(0, {str(path_insert)!r})\n")
    lines.extend(f"import {name}\n" for name in imports)
    run_coverage_probe(root, "".join(lines), data_file=data)
    return root, base


def _run_main(root: Path, base: str, capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = coverage_own_diff.main(["--root", str(root), "--base", base, *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_real_git_diff_changed_lines_selects_added_python_lines_only(tmp_path: Path) -> None:
    """Kills mutant: counting deleted/non-Python lines from a synthetic diff string."""
    root, base = _stand_up(
        tmp_path,
        base_utils="line1\nline2\n",
        head_utils="line1\nadded\nline2\n",
        base_extra={"scripts/data.json": '{"x": 1}\n', "utils/gone.py": "gone\n"},
        head_extra={"scripts/data.json": '{"x": 2}\n', "utils/gone.py": None},
    )
    assert (root / "utils/gone.py").exists() is False
    diff = _git(root, "diff", "--unified=0", "--no-color", base, "HEAD", "--", "scripts", "utils")
    changed = coverage_own_diff.changed_lines(diff.decode("utf-8"))
    assert changed == {"utils/mod.py": {2}}
    context_diff = _git(root, "diff", "--unified=3", "--no-color", base, "HEAD", "--", "scripts", "utils")
    assert " line1" in context_diff.decode("utf-8")
    assert coverage_own_diff.changed_lines(context_diff.decode("utf-8")) == {"utils/mod.py": {2}}


def test_base_commit_uses_default_ref_for_empty_or_zero_base(tmp_path: Path) -> None:
    """Kills mutant: an initial-push empty/zero base skips the default base resolution."""
    root, base = _stand_up(tmp_path, head_utils="VALUE = 1\nOTHER = 2\n")
    if coverage_own_diff.DEFAULT_BASE.startswith("origin/"):
        _git(root, "update-ref", f"refs/remotes/{coverage_own_diff.DEFAULT_BASE}", base)
    assert coverage_own_diff._base_commit("", root) == base
    assert coverage_own_diff._base_commit("0", root) == base


def test_main_passes_when_every_changed_line_is_executed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutants M-COV-FAIL and M-COV-MSG: real executed data must print the exact line."""
    root, base = _prepared_repo(tmp_path, imports=("utils.mod",), head_utils="VALUE = 1\nOTHER = 2\n")
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (0, SUCCESS_ONE, "")


def test_main_names_each_uncovered_changed_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-COV-ALWAYS-PASS: real unexecuted changed line must fail named."""
    root, base = _prepared_repo(
        tmp_path,
        imports=("utils.mod",),
        base_utils="def kept():\n    return 1\n",
        head_utils="def kept():\n    extra = 2\n    return 1\n",
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (
        1,
        "",
        "own-diff coverage: utils/mod.py:2: changed line is not executed\n",
    )


def test_main_refuses_a_touched_own_code_file_outside_the_coverage_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: real unmeasured touched file must name the scope refusal."""
    root, base = _prepared_repo(tmp_path, imports=("scripts.mod",), head_utils="VALUE = 1\nTOUCHED = 2\n")
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (1, "", SCOPE_REFUSAL)


def test_main_keeps_an_outside_root_measured_path_quiet_and_still_reports_touched_unmeasured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: failing on an outside-root measured file while masking touched unmeasured."""
    outside = tmp_path / "outside_mod.py"
    _write(outside, "VALUE = 1\n")
    root, base = _prepared_repo(
        tmp_path / "pass",
        imports=("utils.mod", "outside_mod"),
        path_insert=tmp_path,
        head_utils="VALUE = 1\nOTHER = 2\n",
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (0, SUCCESS_ONE, "")
    second, second_base = _prepared_repo(
        tmp_path / "fail",
        imports=("scripts.mod", "outside_mod"),
        path_insert=tmp_path,
        head_utils="VALUE = 1\nTOUCHED = 2\n",
    )
    monkeypatch.chdir(second)
    assert _run_main(second, second_base, capsys) == (1, "", SCOPE_REFUSAL)


def test_main_normalizes_absolute_measured_paths_when_relative_files_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant N16: absolute measured paths must normalize onto repo-relative changed paths."""
    root, base = _prepared_repo(
        tmp_path,
        imports=("utils.mod",),
        head_utils="VALUE = 1\nOTHER = 2\n",
        relative_files=False,
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (0, SUCCESS_ONE, "")


def test_main_refuses_missing_data_and_unresolvable_base_exact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutants: passing without data or with an unresolved base ref."""
    root, base = _stand_up(tmp_path, head_utils="VALUE = 1\nOTHER = 2\n")
    monkeypatch.chdir(root)
    missing = (
        f"own-diff coverage: coverage data is missing at {root.resolve() / coverage_own_diff.DATA_FILE}\n"
    )
    assert _run_main(root, base, capsys) == (1, "", missing)
    assert _run_main(root, "missing-base", capsys) == (
        1,
        "",
        "own-diff coverage: cannot resolve base ref 'missing-base'\n",
    )


def test_main_reports_a_git_diff_failure_when_the_blob_object_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: treating a failed git diff as an empty diff."""
    root, base = _stand_up(tmp_path, head_utils="VALUE = 1\nOTHER = 2\n")
    blob = _git(root, "rev-parse", "HEAD:utils/mod.py").decode("utf-8").strip()
    loose = root / ".git" / "objects" / blob[:2] / blob[2:]
    assert loose.is_file()
    loose.unlink()
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (
        1,
        "",
        "own-diff coverage: git diff failed for the own-code roots\n",
    )


def test_main_accepts_an_explicit_coverage_file_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: ignoring --coverage-file and reading the root default instead."""
    override = tmp_path / "elsewhere.coverage"
    root, base = _prepared_repo(
        tmp_path,
        imports=("utils.mod",),
        data_file=override,
        head_utils="VALUE = 1\nOTHER = 2\n",
    )
    assert not (root / coverage_own_diff.DATA_FILE).exists()
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys, "--coverage-file", str(override)) == (0, SUCCESS_ONE, "")


def test_main_accepts_an_empty_own_code_diff_with_exact_zero_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: reporting a crash or nonzero for an empty own-code diff."""
    root, base = _prepared_repo(tmp_path, imports=("scripts.mod",), head_extra={"README.md": "docs\n"})
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (0, SUCCESS_ZERO, "")


def test_module_guard_runs_main_and_exits_with_its_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: dropping the __main__ guard so running the module does nothing."""
    monkeypatch.setattr(sys, "argv", ["coverage_own_diff.py", "--help"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(REPO_ROOT / "scripts" / "coverage_own_diff.py"), run_name="__main__")
    assert exited.value.code == 0
    assert "Own-code diff coverage" in capsys.readouterr().out
