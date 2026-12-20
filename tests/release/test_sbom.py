"""Tests for scripts/release/sbom.py."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from scripts.release import _common
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner

_run_script = _make_script_runner("sbom.py")
_TAG = "crawlutron-v0.7.0"


def _loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the entrypoint in a scratch CWD with the required release environment."""
    module = load_script("sbom")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TAG", _TAG)
    monkeypatch.setenv("GH_TOKEN", "gh-token")
    return module


def _write_outputs(command: list[str]) -> None:
    """Write the lock or SBOM file a successful tool invocation would produce."""
    if command[1:2] == ["export"]:
        Path(command[command.index("-o") + 1]).write_text("# workspace lock\n", encoding="utf-8")
    elif "cyclonedx-py" in command:
        Path(command[command.index("-o") + 1]).write_text('{"bomFormat":"CycloneDX"}\n', encoding="utf-8")


def _recording_run(commands: list[list[str]]):
    """A _run double that records argv and materialises the tool's output file."""

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(list(command))
        _write_outputs(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    return run


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, recording: bool = False
) -> tuple[ModuleType, list[list[str]]]:
    """Load the module with release env and a recorded command list for success flows."""
    module = _loaded(tmp_path, monkeypatch)
    commands: list[list[str]] = []
    if recording:
        monkeypatch.setattr(module, "_run", _recording_run(commands))
    return module, commands


def _tool_failure(
    calls: list[list[str]], *, fail_export: bool, message: str
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A _run double failing export or SBOM generation while recording argv."""

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(command))
        if fail_export:
            return subprocess.CompletedProcess(command, 1, "", message)
        if command[1:2] == ["export"]:
            _write_outputs(command)
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 1, "", message)

    return run


def _failed_run(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> tuple[int, str, list[tuple[object, ...]]]:
    """Run one failing tool double and return its exit code, stderr and uploads."""
    monkeypatch.setattr(module, "_run", run)
    uploads = _capture_upload(module, monkeypatch)
    code = _exit_code(module)
    return code, capsys.readouterr().err, uploads


def _capture_upload(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
    """Record every _gh_release_upload call argument tuple without spawning gh."""
    uploads: list[tuple[object, ...]] = []
    monkeypatch.setattr(module, "_gh_release_upload", lambda *args: uploads.append(args))
    return uploads


def _exit_code(module: ModuleType) -> int:
    """Run main() and return the SystemExit code it raised."""
    with pytest.raises(SystemExit) as refusal:
        module.main()
    code = refusal.value.code
    assert isinstance(code, int)
    return code


class TestSbom:
    """Tests for the sbom.py entrypoint."""

    def test_missing_tag_is_error(self) -> None:
        """Kills mutant: proceeding without TAG to exit 0 instead of exit 2."""
        result = _run_script({"GH_TOKEN": "dummy"})
        assert result.returncode == 2
        assert "TAG environment variable is required" in result.stderr

    def test_missing_gh_token_is_error(self) -> None:
        """Kills mutant: proceeding without GH_TOKEN to exit 0 instead of exit 2."""
        result = _run_script({"TAG": "crawlutron-v0.5.2"})
        assert result.returncode == 2
        assert "GH_TOKEN environment variable is required" in result.stderr

    def test_main_exports_generates_and_uploads_the_workspace_sbom(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Kills mutant: old sbom.cdx.json path, changed export argv or wrong upload target."""
        module, commands = _setup(tmp_path, monkeypatch, recording=True)
        uploads = _capture_upload(module, monkeypatch)
        assert module.main() == 0
        assert len(commands) == 2
        export = commands[0]
        assert export[:8] == [
            module.UV,
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-workspace",
            "--format",
            "requirements-txt",
            "-o",
        ]
        assert len(export) == 9
        assert export[8].endswith("-lock.txt")
        assert "--package" not in export
        assert commands[1] == [
            module.UV,
            "tool",
            "run",
            "--from",
            "cyclonedx-bom==8.0.1",
            "cyclonedx-py",
            "requirements",
            export[8],
            "-o",
            "workspace-sbom.cdx.json",
            "--of",
            "json",
        ]
        assert (tmp_path / "workspace-sbom.cdx.json").read_text(encoding="utf-8") == (
            '{"bomFormat":"CycloneDX"}\n'
        )
        assert not (tmp_path / "sbom.cdx.json").exists()
        assert uploads == [(_TAG, "gh-token", ["workspace-sbom.cdx.json"], "SBOM upload failed")]
        assert f"SBOM attached to release tag: {_TAG}" in capsys.readouterr().out

    def test_lock_export_uses_frozen(self) -> None:
        """Kills mutant: regenerating the lock with `uv lock` instead of frozen export."""
        source = read_file_text(REPO_ROOT / "scripts" / "release" / "sbom.py")
        assert "--frozen" in source
        assert '"export"' in source
        assert "UV" in source
        assert "uv lock" not in source

    def test_export_failure_exits_3_without_generating_or_uploading(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Kills mutant: continuing to generate or upload after the lock export failed."""
        module, calls = _setup(tmp_path, monkeypatch)
        failing_export = _tool_failure(calls, fail_export=True, message="export exploded")
        code, err, uploads = _failed_run(module, monkeypatch, capsys, failing_export)
        assert code == 3
        assert "Lock export failed: export exploded" in err
        assert len(calls) == 1
        assert uploads == []

    def test_sbom_generation_failure_exits_3_without_upload(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Kills mutant: uploading a missing or failed SBOM after cyclonedx failed."""
        module, calls = _setup(tmp_path, monkeypatch)
        failing_bom = _tool_failure(calls, fail_export=False, message="bom failed")
        monkeypatch.setattr(module, "_run", failing_bom)
        uploads = _capture_upload(module, monkeypatch)
        with pytest.raises(SystemExit) as refusal:
            module.main()
        assert refusal.value.code == 3
        assert "SBOM generation failed: bom failed" in capsys.readouterr().err
        assert len(calls) == 2
        assert uploads == []
        assert not (tmp_path / "workspace-sbom.cdx.json").exists()

    def test_upload_failure_exits_4(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Kills mutant: swallowing the gh release upload failure instead of exiting 4."""
        module, _commands = _setup(tmp_path, monkeypatch, recording=True)
        monkeypatch.setattr(
            _common,
            "_run",
            lambda command, **_kwargs: subprocess.CompletedProcess(command, 1, "", "upload denied"),
        )
        assert _exit_code(module) == 4
        assert "SBOM upload failed: upload denied" in capsys.readouterr().err

    def test_cyclonedx_bom_version_pinned(self) -> None:
        """Kills mutant: invoking an unpinned cyclonedx-bom version."""
        source = read_file_text(REPO_ROOT / "scripts" / "release" / "sbom.py")
        assert "cyclonedx-bom==8.0.1" in source
        assert "workspace-sbom.cdx.json" in source
        assert "whole-workspace" in source

    def test_release_docs_name_the_whole_workspace_sbom_asset(self) -> None:
        """Kills mutant: restoring bare dependency-SBOM docs or the old sbom.cdx.json asset."""
        for relative in ("docs/RELEASE.md", "docs/REHEARSAL-SPEC.md"):
            text = read_file_text(REPO_ROOT / relative)
            assert "whole-workspace dependency SBOM" in text, relative
            assert "workspace-sbom.cdx.json" in text, relative
            assert "`sbom.cdx.json`" not in text, relative
        module = load_script("sbom")
        assert module.__doc__ is not None and "whole-workspace" in module.__doc__
        assert "workspace-sbom.cdx.json" in module.__doc__

    def test_workflow_keeps_the_sbom_job_and_names_the_whole_workspace_label(self) -> None:
        """Kills mutant: renaming the sbom job id or restoring the unwrapped label."""
        workflow = read_file_text(REPO_ROOT / ".github/workflows/release.yml")
        assert "\n  sbom:\n" in workflow
        assert (
            "Attach the whole-workspace dependency SBOM to the ${{ matrix.package.name }} release" in workflow
        )
        assert "Attach the dependency SBOM to the" not in workflow
