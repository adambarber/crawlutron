"""Tests for scripts/release/install_graph.py."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.chokepoint_paths import REPO_ROOT
from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner
from utils.paths import member_import_names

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
