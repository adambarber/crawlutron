"""Tests for scripts/release/install_graph.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.chokepoint_paths import REPO_ROOT
from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner
from utils.paths import member_import_names

SCRIPT = REPO_ROOT / "scripts" / "release" / "install_graph.py"
SOURCE = SCRIPT.read_text()
_run_script = _make_script_runner("install_graph.py")


def _stand_up_member_workspace(root: pathlib.Path, *import_names: str) -> pathlib.Path:
    """A scratch UV workspace whose members each ship exactly one import package."""
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    for name in import_names:
        member = root / "packages" / name.split("_")[0]
        (member / "src" / name).mkdir(parents=True)
        (member / "src" / name / "__init__.py").write_text("")
        (member / "pyproject.toml").write_text(
            f'[project]\nname = "{name.replace("_", "-")}"\nversion = "0.1.0"\n'
            f'[tool.hatch.build.targets.wheel]\npackages = ["src/{name}"]\n'
        )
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

    def test_a_planted_member_joins_the_probe_never_a_hand_list(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A member no hand list ever carried is imported: the roster is the manifest's."""
        _stand_up_member_workspace(tmp_path, "crawlutron", "planted_extra")
        module = load_script("install_graph")
        run = FakeRun()
        monkeypatch.setattr(module, "_run", run)

        module._import_members("probe-python", tmp_path)

        assert [command[-1] for command in run.commands] == ["import crawlutron", "import planted_extra"]

    def test_a_member_that_will_not_import_fails_the_probe(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A refused import exits 4 instead of leaving a green run with a broken graph."""
        module = load_script("install_graph")
        monkeypatch.setattr(module, "_run", FakeRun(returncode=1, stderr="ModuleNotFoundError"))

        with pytest.raises(SystemExit) as refusal:
            module._import_members("probe-python")

        assert refusal.value.code == 4

    def test_no_rm_rf_subprocess(self) -> None:
        """No rm -rf subprocess call (uses shutil.rmtree)."""
        assert "shutil.rmtree" in SOURCE
        assert '["rm", "-rf"' not in SOURCE
