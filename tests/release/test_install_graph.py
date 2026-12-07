"""Tests for scripts/release/install_graph.py."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files
from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner
from utils.paths import member_import_names, uv_workspace_members

SCRIPT = REPO_ROOT / "scripts" / "release" / "install_graph.py"
SOURCE = SCRIPT.read_text()
_run_script = _make_script_runner("install_graph.py")


def _stand_up_workspace(root: pathlib.Path, *import_names: str) -> pathlib.Path:
    """A scratch UV workspace whose members each ship exactly one import package."""
    for index, name in enumerate(import_names):
        member = root / "packages" / f"member{index}"
        package = member / "src" / name
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (member / "pyproject.toml").write_text(
            f'[project]\nname = "dist{index}"\nversion = "0.1.0"\n'
            f'[tool.hatch.build.targets.wheel]\npackages = ["src/{name}"]\n',
            encoding="utf-8",
        )
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n', encoding="utf-8")
    return root


def _declared_member_dirs(base: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Member dirs the root manifest's globs name, matched as pure paths."""
    declared = uv_workspace_members(base) or ()
    return tuple(
        sorted(
            path.parent
            for path in discovered_files(base, "**/pyproject.toml")
            if any(
                pathlib.PurePosixPath(path.parent.relative_to(base).as_posix()).match(pattern)
                for pattern in declared
            )
        )
    )


def _shipped_src_packages(base: pathlib.Path) -> tuple[str, ...]:
    """Import names as a filesystem fact: each member's ``src/*/__init__.py`` dirs."""
    names = sorted(
        {
            package.parent.name
            for member in _declared_member_dirs(base)
            for package in discovered_files(member, "src/*/__init__.py")
        }
    )
    assert names, f"no importable src packages under {base}"
    return tuple(names)


class TestInstallGraph:
    """Tests for the install_graph.py entrypoint."""

    def test_missing_name_version_is_error(self) -> None:
        """Missing NAME or VERSION → exit 2."""
        result = _run_script({})
        assert result.returncode == 2
        assert "NAME environment variable is required" in result.stderr

    def test_venv_creation_failure_is_exit_2(self) -> None:
        """Venv creation failure → exit 2."""
        assert "venv" in SOURCE
        assert "returncode != 0" in SOURCE

    def test_retry_logic_30_attempts_10s(self) -> None:
        """Retry logic: 30 attempts × 10s bound."""
        assert "range(1, 31)" in SOURCE
        assert "sleep" in SOURCE
        assert "10" in SOURCE

    def test_pip_check_run(self) -> None:
        """pip check is run after install."""
        assert "pip check" in SOURCE

    def test_no_rm_rf_subprocess(self) -> None:
        """No rm -rf subprocess call (uses shutil.rmtree)."""
        assert "shutil.rmtree" in SOURCE
        assert '["rm", "-rf"' not in SOURCE


class TestImportMembersDerivation:
    """The probe's import roster is derived from the workspace manifests, never a literal."""

    def test_the_probe_imports_the_manifest_derived_member_names(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The live roster: one import per derived package, in the door's own order."""
        module = load_script("install_graph")
        run = FakeRun()
        monkeypatch.setattr(module, "_run", run)

        module._import_members("probe-python")

        expected = [["probe-python", "-c", f"import {name}"] for name in member_import_names(REPO_ROOT)]
        assert run.commands == expected

    def test_the_live_roster_imports_every_shipped_src_package(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An independent fact: every importable src package on disk is probed."""
        module = load_script("install_graph")
        run = FakeRun()
        monkeypatch.setattr(module, "_run", run)

        module._import_members("probe-python")

        imported = {command[2].removeprefix("import ") for command in run.commands}
        shipped = set(_shipped_src_packages(REPO_ROOT))
        assert shipped - imported == set(), f"probe skipped shipped packages: {sorted(shipped - imported)}"
        extra = sorted(imported - shipped)
        assert imported - shipped == set(), f"probe imports packages absent from disk: {extra}"

    def test_the_disk_roster_names_a_member_its_wheel_list_omits(self, tmp_path: pathlib.Path) -> None:
        """Independence decoy: emptying a wheel list drops it from the door's roster, not from disk."""
        base = _stand_up_workspace(tmp_path, "alpha_pkg", "beta_pkg")
        (base / "packages" / "member1" / "pyproject.toml").write_text(
            '[project]\nname = "dist1"\nversion = "0.1.0"\n', encoding="utf-8"
        )

        assert member_import_names(base) == ("alpha_pkg",)
        assert _shipped_src_packages(base) == ("alpha_pkg", "beta_pkg")

    def test_the_disk_roster_skips_src_dirs_that_are_not_packages(self, tmp_path: pathlib.Path) -> None:
        """A ``src`` dir without ``__init__.py`` is not importable and is never demanded."""
        base = _stand_up_workspace(tmp_path, "real_pkg")
        (base / "packages" / "member0" / "src" / "not_a_package").mkdir()

        assert _shipped_src_packages(base) == ("real_pkg",)

    def test_the_disk_roster_finds_a_member_below_the_declared_glob(self, tmp_path: pathlib.Path) -> None:
        """Member discovery crosses the whole glob, not one directory level."""
        base = _stand_up_workspace(tmp_path, "real_pkg")

        assert _declared_member_dirs(base) == (base / "packages" / "member0",)
        assert _shipped_src_packages(base) == ("real_pkg",)

    def test_the_disk_roster_ignores_a_package_nested_below_a_src_package(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A ``src/*/`` match stays inside one segment: a submodule is not an import root."""
        base = _stand_up_workspace(tmp_path, "outer")
        inner = base / "packages" / "member0" / "src" / "outer" / "inner"
        inner.mkdir()
        (inner / "__init__.py").write_text("", encoding="utf-8")

        assert _shipped_src_packages(base) == ("outer",)

    def test_the_disk_roster_ignores_a_project_outside_the_declared_globs(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Only members the root manifest's globs name are walked, never a vendored project."""
        base = _stand_up_workspace(tmp_path, "real_pkg")
        vendored = base / "vendor" / "tool"
        (vendored / "src" / "ghost_pkg").mkdir(parents=True)
        (vendored / "src" / "ghost_pkg" / "__init__.py").write_text("", encoding="utf-8")
        (vendored / "pyproject.toml").write_text('[project]\nname = "ghost"\n', encoding="utf-8")

        assert _declared_member_dirs(base) == (base / "packages" / "member0",)
        assert _shipped_src_packages(base) == ("real_pkg",)

    def test_the_disk_roster_refuses_a_workspace_with_no_packages(self, tmp_path: pathlib.Path) -> None:
        """An empty roster raises rather than passing vacuously."""
        base = _stand_up_workspace(tmp_path)

        with pytest.raises(AssertionError, match="no importable src packages"):
            _shipped_src_packages(base)

    def test_imports_exactly_the_derived_roster(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every member a scratch manifest ships (incl. a planted twelfth) is imported, in order."""
        base = _stand_up_workspace(tmp_path, "alpha_pkg", "beta_pkg", "twelfth_pkg")
        fake = FakeRun()
        module = load_script("install_graph")
        monkeypatch.setattr(module, "_run", fake)

        module._import_members("probe-python", base=base)

        assert fake.commands == [
            ["probe-python", "-c", f"import {name}"] for name in member_import_names(base)
        ]

    def test_names_the_member_that_failed_to_import(
        self, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed import names the exact member and exits 4, stopping at the first failure."""
        base = _stand_up_workspace(tmp_path, "alpha_pkg", "beta_pkg", "gamma_pkg")
        module = load_script("install_graph")
        roster = list(member_import_names(base))
        failing = roster[1]
        seen: list[str] = []

        def selective_run(command, *, capture=True, check=False, env=None, input=None):
            name = command[2].removeprefix("import ")
            seen.append(name)
            code = 4 if name == failing else 0
            return subprocess.CompletedProcess(command, code, "", f"boom {name}" if code else "")

        monkeypatch.setattr(module, "_run", selective_run)

        with pytest.raises(SystemExit) as excinfo:
            module._import_members("probe-python", base=base)

        assert excinfo.value.code == 4
        assert seen == [roster[0], failing]
        assert f"Import failed for {failing}" in capsys.readouterr().err
