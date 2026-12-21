"""Real-repository and real-coverage-data rows for the own-code diff guard."""

from __future__ import annotations

import os
import runpy
import shlex
import shutil
import sys
from pathlib import Path
from typing import TypedDict, Unpack

import pytest

from scripts import coverage_own_diff
from tests._coverage_contract import run_coverage_probe
from tests._coverage_repo import git_output as _git
from tests._coverage_repo import write_text as _write
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT

SUCCESS_ONE = "own-diff coverage: 1 touched own-code file(s), 1 changed line(s), 0 uncovered\n"
SUCCESS_ZERO = "own-diff coverage: 0 touched own-code file(s), 0 changed line(s), 0 uncovered\n"
SCOPE_REFUSAL = "own-diff coverage: utils/mod.py: touched own-code file is outside the coverage scope\n"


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


def test_main_resolves_origin_main_for_empty_or_zero_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-DIFF-DEFAULT-BASE: empty/zero --base must fall back to origin/main."""
    root, base = _prepared_repo(tmp_path, imports=("utils.mod",), head_utils="VALUE = 1\nOTHER = 2\n")
    _git(root, "update-ref", "refs/remotes/origin/main", base)
    monkeypatch.chdir(root)
    assert _run_main(root, "", capsys) == (0, SUCCESS_ONE, "")
    assert _run_main(root, "0", capsys) == (0, SUCCESS_ONE, "")


def test_main_counts_lines_after_added_line_spelling_a_hunk_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-DIFF-PREFIX-SCANNER: added '++ hidden' content is a line, not a header."""
    root, base = _prepared_repo(
        tmp_path,
        imports=("utils.mod",),
        head_utils=(
            'VALUE = 1\nBANNER = """\n++ hidden\n"""\ndef unused():\n    after = 1\n    return after\n'
        ),
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (
        1,
        "",
        "own-diff coverage: utils/mod.py:6: changed line is not executed\n"
        "own-diff coverage: utils/mod.py:7: changed line is not executed\n",
    )


def test_main_keeps_a_header_like_added_line_in_its_own_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-DIFF-HUNK-STATE: '+++ b/other.py' inside a hunk is added content."""
    root, base = _prepared_repo(
        tmp_path,
        imports=("utils.mod",),
        head_utils='VALUE = 1\nBANNER = """\n++ b/other.py\n"""\ndef unused():\n    after = 1\n',
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (
        1,
        "",
        "own-diff coverage: utils/mod.py:6: changed line is not executed\n",
    )


@pytest.mark.parametrize(
    "relative",
    ["utils/caf\u00e9.py", "utils/space name.py", "utils/line\nbreak.py", 'utils/quote"name.py'],
)
def test_main_decodes_git_paths_exactly(
    relative: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills mutant M-DIFF-QUOTED: non-ASCII, space-tab, C-quoted and quote paths decode exactly."""
    root, base = _prepared_repo(
        tmp_path,
        imports=("scripts.mod",),
        base_extra={relative: "A = 1\n"},
        head_extra={relative: "A = 1\nB = 2\n"},
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (
        1,
        "",
        f"own-diff coverage: {relative}: touched own-code file is outside the coverage scope\n",
    )


def test_main_reports_a_surviving_pure_deletion_as_touched_zero_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-DIFF-DELETE-AS-ADD: a surviving pure deletion has zero changed lines."""
    root, base = _prepared_repo(
        tmp_path,
        imports=("utils.mod",),
        base_utils="VALUE = 1\nGONE = 2\n",
        head_utils="VALUE = 1\n",
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (
        0,
        "own-diff coverage: 1 touched own-code file(s), 0 changed line(s), 0 uncovered\n",
        "",
    )


def test_main_ignores_a_whole_file_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: counting a deleted /dev/null path as a touched own-code file."""
    root, base = _prepared_repo(
        tmp_path,
        imports=("scripts.mod",),
        base_extra={"utils/gone.py": "gone\n"},
        head_extra={"utils/gone.py": None},
    )
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (0, SUCCESS_ZERO, "")


def test_main_refuses_a_malformed_git_diff_exact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: leaking DiffParseError or treating a malformed diff as empty."""
    root, base = _stand_up(tmp_path, head_utils="VALUE = 1\nOTHER = 2\n")
    malformed = "--- a/utils/mod.py\n+++ b/utils/mod.py\n@@ -1 +1 @@\nbroken\n"
    real_git = shutil.which("git")
    assert real_git is not None
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text(
        '#!/bin/sh\nfor arg in "$@"; do\n  if [ "$arg" = "diff" ]; then\n'
        f"    printf '%s' {shlex.quote(malformed)}\n    exit 0\n  fi\ndone\n"
        f'exec {shlex.quote(real_git)} "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (
        1,
        "",
        "own-diff coverage: malformed git diff: unrecognized diff line inside hunk: 'broken'\n",
    )


def test_main_passes_when_every_changed_line_is_executed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutants M-COV-FAIL and M-COV-MSG: real executed data must print the exact line."""
    root, base = _prepared_repo(tmp_path, imports=("utils.mod",), head_utils="VALUE = 1\nOTHER = 2\n")
    monkeypatch.chdir(root)
    assert _run_main(root, base, capsys) == (0, SUCCESS_ONE, "")


def test_main_from_foreign_cwd_anchors_config_and_measured_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutants M-COV-CWD-CONFIG and M-COV-CWD-MORFS: a foreign CWD still measures root."""
    root, base = _prepared_repo(tmp_path, imports=("utils.mod",), head_utils="VALUE = 1\nOTHER = 2\n")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    monkeypatch.chdir(foreign)
    assert _run_main(root, base, capsys) == (0, SUCCESS_ONE, "")


def test_cli_from_foreign_cwd_reports_exact_success_without_traceback(tmp_path: Path) -> None:
    """Kills the CWD-relative traceback: the real CLI from elsewhere prints exact success."""
    root, base = _prepared_repo(tmp_path, imports=("utils.mod",), head_utils="VALUE = 1\nOTHER = 2\n")
    foreign = tmp_path / "elsewhere"
    foreign.mkdir()
    proc = run_cmd(
        [sys.executable, "-m", "scripts.coverage_own_diff", "--root", str(root), "--base", base],
        cwd=foreign,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    assert proc.returncode == 0
    assert proc.stdout == SUCCESS_ONE
    assert proc.stderr == ""
    assert "Traceback" not in proc.stderr and "NoSource" not in proc.stderr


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


def _run_module(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> SystemExit:
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(REPO_ROOT / "scripts" / "coverage_own_diff.py"), run_name="__main__")
    return exited.value


def test_module_guard_runs_help_on_argv(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: dropping the __main__ entry so running the module prints no help."""
    exited = _run_module(monkeypatch, ["coverage_own_diff.py", "--help"])
    assert exited.code == 0
    assert "Own-code diff coverage" in capsys.readouterr().out


def test_module_guard_exits_with_main_return_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: replace raise SystemExit(main()) with a bare main() call."""
    root, base = _stand_up(tmp_path, head_utils="VALUE = 1\nOTHER = 2\n")
    capsys.readouterr()
    exited = _run_module(monkeypatch, ["coverage_own_diff.py", "--root", str(root), "--base", base])
    assert exited.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    missing = root.resolve() / coverage_own_diff.DATA_FILE
    assert captured.err == f"own-diff coverage: coverage data is missing at {missing}\n"
