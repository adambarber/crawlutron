"""Tests for scripts/release/sbom.py at the one subprocess seam."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from scripts.release import _common
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._script_loader import load_script

_TAG = "crawlutron-v0.7.0"
_UV = "uv"
_SBOM = "workspace-sbom.cdx.json"
_EXPORT_PREFIX = ["export", "--frozen", "--no-dev", "--no-emit-workspace", "--format", "requirements-txt"]
_CYCLONEDX = [
    _UV,
    "tool",
    "run",
    "--from",
    "cyclonedx-bom==8.0.1",
    "cyclonedx-py",
    "requirements",
]


class _FakeSubprocess:
    """A subprocess.run double that records exact argv/kwargs and writes tool outputs."""

    def __init__(self, fail: str | None = None) -> None:
        self.fail = fail
        self.commands: list[list[str]] = []
        self.kwargs: list[dict[str, object]] = []
        self.lock_path: Path | None = None
        self.lock_parent: Path | None = None
        self.lock_parents: list[Path] = []
        self.temp_existed_at_upload: bool | None = None

    def run(self, command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        args = list(command)
        self.commands.append(args)
        self.kwargs.append(dict(kwargs))
        if args[:2] == ["gh", "release"]:
            self.temp_existed_at_upload = self.lock_parent is not None and self.lock_parent.exists()
            if self.fail == "upload":
                return subprocess.CompletedProcess(args, 1, "", "upload denied")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[1:2] == ["export"]:
            self.lock_path = Path(args[args.index("-o") + 1])
            self.lock_parent = self.lock_path.parent
            self.lock_parents.append(self.lock_parent)
            if self.fail == "export":
                return subprocess.CompletedProcess(args, 1, "", "export exploded")
            self.lock_path.write_text("# workspace lock\n", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, "", "")
        if "cyclonedx-py" in args:
            if self.fail == "sbom":
                return subprocess.CompletedProcess(args, 1, "", "bom failed")
            Path(args[args.index("-o") + 1]).write_text('{"bomFormat":"CycloneDX"}\n', encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected command {args!r}")


def _loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the entrypoint in a scratch CWD with its env and a private temp root."""
    module = load_script("sbom")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TAG", _TAG)
    monkeypatch.setenv("GH_TOKEN", "gh-token")
    scratch_root = tmp_path / "osp"
    scratch_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_root))
    return module


def _install(monkeypatch: pytest.MonkeyPatch, fake: _FakeSubprocess) -> None:
    """Patch the one subprocess seam so _common._run and _gh_release_upload run real."""
    monkeypatch.setattr(_common.subprocess, "run", fake.run)


def _exit(module: ModuleType) -> int:
    with pytest.raises(SystemExit) as refusal:
        module.main()
    code = refusal.value.code
    assert isinstance(code, int)
    return code


@pytest.mark.parametrize(
    ("variable", "message"),
    [
        ("TAG", "ERROR: TAG environment variable is required"),
        ("GH_TOKEN", "ERROR: GH_TOKEN environment variable is required"),
    ],
)
def test_missing_env_exits_2_with_exact_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    variable: str,
    message: str,
) -> None:
    """Kills mutant: proceeding without TAG/GH_TOKEN to exit 0 instead of exact exit 2."""
    module = _loaded(tmp_path, monkeypatch)
    monkeypatch.delenv(variable)
    fake = _FakeSubprocess()
    _install(monkeypatch, fake)
    assert _exit(module) == 2
    assert capsys.readouterr().err == f"{message}\n"
    assert fake.commands == []


def _successful_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _FakeSubprocess]:
    module = _loaded(tmp_path, monkeypatch)
    fake = _FakeSubprocess()
    _install(monkeypatch, fake)
    return module, fake


def test_main_exports_generates_attaches_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: old sbom path, changed argv/env, or temp dir left behind."""
    module, fake = _successful_setup(tmp_path, monkeypatch)
    assert module.main() == 0
    assert len(fake.commands) == 3
    export, cyclonedx, upload = fake.commands
    assert fake.lock_path is not None and fake.lock_parent is not None
    assert export == [_UV, *_EXPORT_PREFIX, "-o", str(fake.lock_path)]
    assert fake.lock_path.name == "workspace-lock.txt"
    assert fake.lock_parent.name.startswith("crawlutron-sbom-")
    assert fake.lock_parent.parent == tmp_path / "osp"
    assert cyclonedx == [*_CYCLONEDX, str(fake.lock_path), "-o", _SBOM, "--of", "json"]
    assert upload == ["gh", "release", "upload", _TAG, _SBOM, "--clobber"]
    assert fake.temp_existed_at_upload is False
    assert not fake.lock_parent.exists()
    assert read_file_text(tmp_path / _SBOM) == '{"bomFormat":"CycloneDX"}\n'
    assert not (tmp_path / "sbom.cdx.json").exists()
    assert capsys.readouterr().out == f"SBOM attached to release tag: {_TAG}\n"


def test_gh_upload_forwards_the_explicit_token_over_a_distinct_ambient_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills mutant S10: dropping the explicit GH_TOKEN from the forwarded upload env."""
    monkeypatch.setenv("GH_TOKEN", "ambient-token")
    monkeypatch.setenv("OTHER_VAR", "kept")
    fake = _FakeSubprocess()
    _install(monkeypatch, fake)
    _common._gh_release_upload(_TAG, "forwarded-token", [_SBOM], "SBOM upload failed")
    assert fake.kwargs[0]["env"] == {**os.environ, "GH_TOKEN": "forwarded-token"}
    assert os.environ["GH_TOKEN"] == "ambient-token"


def test_repeated_runs_leave_zero_temp_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: NamedTemporaryFile(delete=False) leaking one lock file per run."""
    module, fake = _successful_setup(tmp_path, monkeypatch)
    assert module.main() == 0
    assert module.main() == 0
    assert len(fake.commands) == 6
    assert len(fake.lock_parents) == 2
    assert len(set(fake.lock_parents)) == 2
    assert all(not parent.exists() for parent in fake.lock_parents)
    assert fake.kwargs[2]["env"] == {**os.environ, "GH_TOKEN": "gh-token"}


def test_export_failure_exits_3_exact_message_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: continuing after export failure or leaking the scratch directory."""
    module = _loaded(tmp_path, monkeypatch)
    fake = _FakeSubprocess(fail="export")
    _install(monkeypatch, fake)
    assert _exit(module) == 3
    assert capsys.readouterr().err == "Lock export failed: export exploded\n"
    assert len(fake.commands) == 1
    assert len(fake.lock_parents) == 1
    assert not fake.lock_parents[0].exists()
    assert not (tmp_path / _SBOM).exists()


def test_sbom_generation_failure_exits_3_exact_message_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: uploading a failed SBOM or leaving the lock directory behind."""
    module = _loaded(tmp_path, monkeypatch)
    fake = _FakeSubprocess(fail="sbom")
    _install(monkeypatch, fake)
    assert _exit(module) == 3
    assert capsys.readouterr().err == "SBOM generation failed: bom failed\n"
    assert len(fake.commands) == 2
    assert fake.lock_parents and not fake.lock_parents[0].exists()
    assert not (tmp_path / _SBOM).exists()


def test_upload_failure_exits_4_exact_message_after_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant: swallowing the real gh upload failure instead of exact exit 4."""
    module = _loaded(tmp_path, monkeypatch)
    fake = _FakeSubprocess(fail="upload")
    _install(monkeypatch, fake)
    assert _exit(module) == 4
    assert capsys.readouterr().err == "SBOM upload failed: upload denied\n"
    assert fake.commands[-1] == ["gh", "release", "upload", _TAG, _SBOM, "--clobber"]
    assert fake.temp_existed_at_upload is False
    assert fake.lock_parents and not fake.lock_parents[0].exists()


def test_workflow_sbom_job_yaml_contract() -> None:
    """Kills mutant: renaming job id, dropping its label, or wiring its command/env wrong."""
    document = yaml.safe_load(read_file_text(REPO_ROOT / ".github/workflows/release.yml"))
    assert isinstance(document, dict)
    jobs = document["jobs"]
    assert isinstance(jobs, dict)
    job = jobs["sbom"]
    assert (
        job["name"] == "Attach the whole-workspace dependency SBOM to the ${{ matrix.package.name }} release"
    )
    assert job["needs"] == ["released", "publish"]
    assert job["permissions"] == {"contents": "write"}
    steps = [step for step in job["steps"] if isinstance(step, dict)]
    producer = [step for step in steps if "scripts.release.sbom" in str(step.get("run", ""))]
    assert len(producer) == 1
    env = producer[0]["env"]
    assert env == {"GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}", "TAG": "${{ matrix.package.tag }}"}
    assert producer[0]["run"] == "python3 -m scripts.release.sbom"
