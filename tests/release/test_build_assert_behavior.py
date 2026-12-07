"""Behavioral exit-code tests for build_assert."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script

_MODULE = load_script("build_assert")


def _fake_wheel(root: Path, version: str, name: str = "package-1.0-py3-none-any.whl") -> None:
    dist = root / "dist"
    dist.mkdir(exist_ok=True)
    dist_info = f"{name.split('-')[0]}-{version}.dist-info/METADATA"
    with zipfile.ZipFile(dist / name, "w") as wheel:
        wheel.writestr(dist_info, f"Version: {version}\n")


def test_no_wheel_exits_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun())
    monkeypatch.setenv("SELECTOR", "package")
    monkeypatch.setenv("EXPECTED_VERSION", "1.0")

    assert _MODULE.main() == 3
    err = capsys.readouterr().err
    assert "no wheel matching package" in err
    assert "wheels present: none" in err


def test_hyphenated_selector_matches_its_underscored_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """PEP 427 escapes the distribution's hyphens, so the glob must too."""
    _fake_wheel(tmp_path, "0.6.0", "crawlutron_safe_url-0.6.0-py3-none-any.whl")
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun())
    monkeypatch.setenv("SELECTOR", "crawlutron-safe-url")
    monkeypatch.setenv("EXPECTED_VERSION", "0.6.0")

    assert _MODULE.main() == 0
    assert "crawlutron_safe_url-0.6.0-py3-none-any.whl: 0.6.0" in capsys.readouterr().out


def test_hyphen_free_selector_still_matches_its_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The root distribution's name is unchanged by the escaping rule."""
    _fake_wheel(tmp_path, "0.6.0", "crawlutron-0.6.0-py3-none-any.whl")
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun())
    monkeypatch.setenv("SELECTOR", "crawlutron")
    monkeypatch.setenv("EXPECTED_VERSION", "0.6.0")

    assert _MODULE.main() == 0


def test_absent_wheel_names_the_selector_and_the_wheels_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A glob miss reports which selector was sought and what dist/ held."""
    _fake_wheel(tmp_path, "0.6.0", "crawlutron_core-0.6.0-py3-none-any.whl")
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun())
    monkeypatch.setenv("SELECTOR", "crawlutron-safe-url")
    monkeypatch.setenv("EXPECTED_VERSION", "0.6.0")

    assert _MODULE.main() == 3
    err = capsys.readouterr().err
    assert "no wheel matching crawlutron-safe-url" in err
    assert "looked for crawlutron_safe_url-*.whl" in err
    assert "crawlutron_core-0.6.0-py3-none-any.whl" in err


def test_a_successful_build_that_wrote_nothing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An empty dist/ after exit 0 must not pass the verify step silently."""
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun())
    monkeypatch.setenv("SELECTOR", "crawlutron-safe-url")
    monkeypatch.setenv("EXPECTED_VERSION", "0.6.0")

    assert _MODULE.main() == 3
    assert "no wheel matching crawlutron-safe-url" in capsys.readouterr().err


def test_build_failure_does_not_read_as_a_glob_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The two refusal shapes stay distinguishable in their messages."""
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun(returncode=1, stderr="boom"))
    monkeypatch.setenv("SELECTOR", "crawlutron-safe-url")
    monkeypatch.setenv("EXPECTED_VERSION", "0.6.0")

    assert _MODULE.main() == 3
    err = capsys.readouterr().err
    assert "Build failed: boom" in err
    assert "no wheel matching" not in err


def test_version_mismatch_exits_four(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_wheel(tmp_path, "9.9")
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun())
    monkeypatch.setenv("SELECTOR", "package")
    monkeypatch.setenv("EXPECTED_VERSION", "1.0")

    assert _MODULE.main() == 4


def test_matching_version_runs_twine_strict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_wheel(tmp_path, "1.0")
    run = FakeRun()
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", run)
    monkeypatch.setenv("SELECTOR", "package")
    monkeypatch.setenv("EXPECTED_VERSION", "1.0")

    assert _MODULE.main() == 0
    assert any("twine" in command and "--strict" in command for command in run.commands)


def test_unrelated_wheel_in_dist_does_not_satisfy_selector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unrelated wheel in shared dist/ must not pass for this selector."""
    dist = tmp_path / "dist"
    dist.mkdir()
    with zipfile.ZipFile(dist / "unrelated-1.0-py3-none-any.whl", "w") as wheel:
        wheel.writestr("unrelated-1.0.dist-info/METADATA", "Version: 1.0\n")
    monkeypatch.setattr(_MODULE, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MODULE, "_run", FakeRun())
    monkeypatch.setenv("SELECTOR", "package")
    monkeypatch.setenv("EXPECTED_VERSION", "1.0")

    assert _MODULE.main() != 0
