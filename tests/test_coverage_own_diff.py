"""Behavioral tests for the own-code diff coverage guard."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

import pytest

from scripts import coverage_own_diff
from tests.chokepoint_paths import REPO_ROOT


class _FakeData:
    def __init__(self, measured: list[str]) -> None:
        self._measured = measured

    def measured_files(self) -> list[str]:
        return self._measured


class _FakeCoverage:
    instances: list[_FakeCoverage] = []
    measured: list[str] = []
    missing: dict[str, set[int]] = {}

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.loaded = False
        _FakeCoverage.instances.append(self)

    def load(self) -> None:
        self.loaded = True

    def get_data(self) -> _FakeData:
        return _FakeData(_FakeCoverage.measured)

    def analysis2(self, path: str) -> tuple[str, list[int], list[int], list[int], str]:
        return path, [], [], sorted(_FakeCoverage.missing.get(path, set())), ""


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n', encoding="utf-8")
    (root / "packages/core").mkdir(parents=True)
    (root / "packages/core/pyproject.toml").write_text(
        '[project]\nname = "sample-core"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (root / "packages/core/mod.py").write_text("", encoding="utf-8")
    (root / "utils").mkdir()
    (root / "utils/mod.py").write_text("\n", encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts/mod.py").write_text("\n", encoding="utf-8")
    (root / ".coverage").write_text("data", encoding="utf-8")
    return root


def test_changed_lines_extracts_added_python_lines_and_ignores_other_paths() -> None:
    """Kills mutant: counting deleted lines or non-Python files as changed."""
    diff = (
        "diff --git a/utils/a.py b/utils/a.py\n"
        "--- a/utils/a.py\n"
        "+++ b/utils/a.py\n"
        "@@ -1,2 +1,3 @@\n"
        " keep\n"
        "+added\n"
        "-removed\n"
        "@@ -8,0 +10,1 @@\n"
        "+later\n"
        "diff --git a/scripts/data.json b/scripts/data.json\n"
        "--- a/scripts/data.json\n"
        "+++ b/scripts/data.json\n"
        "@@ -1 +1 @@\n"
        '+{"x": 1}\n'
        "diff --git a/utils/gone.py b/utils/gone.py\n"
        "--- a/utils/gone.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-gone\n"
    )
    assert coverage_own_diff.changed_lines(diff) == {"utils/a.py": {2, 10}}


def _install_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    measured: list[str],
    missing: dict[str, set[int]],
    merge_base: bytes | None = b"base-sha\n",
    diff: str | None = "--- a/utils/mod.py\n+++ b/utils/mod.py\n@@ -0,0 +1,2 @@\n+line1\n+line2\n",
) -> None:
    _FakeCoverage.instances = []
    _FakeCoverage.measured = measured
    _FakeCoverage.missing = missing
    monkeypatch.setattr(coverage_own_diff.coverage, "Coverage", _FakeCoverage)

    def fake_git(*args: str, root: Path | None = None, **kwargs: object) -> bytes | None:
        del root, kwargs
        if args[:1] == ("merge-base",):
            return merge_base
        if args[:1] == ("diff",):
            return None if diff is None else diff.encode("utf-8")
        raise AssertionError(f"unexpected git call {args}")

    monkeypatch.setattr(coverage_own_diff, "run_git", fake_git)


def test_main_refuses_an_unmeasured_touched_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: claiming coverage for a touched file the tracer never measured."""
    root = _workspace(tmp_path)
    _install_runtime(monkeypatch, measured=[], missing={})
    assert coverage_own_diff.main(["--root", str(root), "--base", "origin/main"]) == 1
    assert capsys.readouterr().err == (
        "own-diff coverage: utils/mod.py: touched own-code file is outside the coverage scope\n"
    )


def test_main_names_each_uncovered_changed_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: ignoring missing statement lines on a changed file."""
    root = _workspace(tmp_path)
    _install_runtime(monkeypatch, measured=["utils/mod.py"], missing={"utils/mod.py": {2}})
    assert coverage_own_diff.main(["--root", str(root), "--base", "0" * 40]) == 1
    assert capsys.readouterr().err == "own-diff coverage: utils/mod.py:2: changed line is not executed\n"


def test_main_passes_when_every_changed_line_is_executed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: refusing a fully covered own-code diff."""
    root = _workspace(tmp_path)
    _install_runtime(monkeypatch, measured=[str(root / "utils/mod.py")], missing={})
    assert coverage_own_diff.main(["--root", str(root), "--base", "origin/main"]) == 0
    assert capsys.readouterr().out == (
        "own-diff coverage: 1 touched own-code file(s), 2 changed line(s), 0 uncovered\n"
    )


def test_main_refuses_missing_data_unresolvable_base_and_git_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutants: passing without data, a base, or a diff."""
    root = _workspace(tmp_path)
    (root / ".coverage").unlink()
    _install_runtime(monkeypatch, measured=[], missing={})
    assert coverage_own_diff.main(["--root", str(root)]) == 1
    assert "coverage data is missing" in capsys.readouterr().err
    _install_runtime(monkeypatch, measured=[], missing={}, merge_base=None)
    assert coverage_own_diff.main(["--root", str(root)]) == 1
    assert "cannot resolve base ref" in capsys.readouterr().err
    _install_runtime(monkeypatch, measured=[], missing={}, diff=None)
    assert coverage_own_diff.main(["--root", str(root)]) == 1
    assert "git diff failed" in capsys.readouterr().err


def test_main_accepts_an_explicit_coverage_file_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: ignoring the explicit coverage-file override."""
    root = _workspace(tmp_path)
    override = tmp_path / "elsewhere.coverage"
    override.write_text("data", encoding="utf-8")
    _install_runtime(monkeypatch, measured=["utils/mod.py"], missing={})
    assert coverage_own_diff.main(["--root", str(root), "--coverage-file", str(override)]) == 0
    assert _FakeCoverage.instances[0].kwargs["data_file"] == str(override)
    assert _FakeCoverage.instances[0].kwargs["config_file"] is True


def test_main_normalizes_absolute_measured_paths_and_rejects_outside_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: failing to normalize measured absolute paths onto changed paths."""
    root = _workspace(tmp_path)
    other = tmp_path / "other.py"
    other.write_text("x = 1\n", encoding="utf-8")
    _install_runtime(monkeypatch, measured=[str(other)], missing={})
    assert coverage_own_diff.main(["--root", str(root)]) == 1
    assert "outside the coverage scope" in capsys.readouterr().err
    _install_runtime(monkeypatch, measured=[str(root / "utils/mod.py")], missing={})
    assert coverage_own_diff.main(["--root", str(root)]) == 0


def test_module_guard_runs_main_and_exits_with_its_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: dropping the __main__ guard so running the module does nothing."""
    monkeypatch.setattr(sys, "argv", ["coverage_own_diff.py", "--help"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(REPO_ROOT / "scripts" / "coverage_own_diff.py"), run_name="__main__")
    assert exited.value.code == 0
    assert "Own-code diff coverage" in capsys.readouterr().out
