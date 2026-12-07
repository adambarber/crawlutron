"""The release render owns SECURITY.md and every internal pin (#2016)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import render_release_pins
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_WORKFLOW = REPO_ROOT / ".github/workflows/release-please.yml"


def _write_tree(root: Path, *, pin: str, security_line: str) -> None:
    """A bumped release tree: manifest at 0.6.0, pins and table still at 0.5."""
    (root / "packages/core").mkdir(parents=True, exist_ok=True)
    (root / "packages/extract").mkdir(parents=True, exist_ok=True)
    (root / ".release-please-manifest.json").write_text(
        json.dumps({".": "0.6.0", "packages/core": "0.6.0", "packages/extract": "0.6.0"}),
        encoding="utf-8",
    )
    packages = {
        path: {"package-name": name}
        for path, name in (
            (".", "crawlutron"),
            ("packages/core", "sample-core"),
            ("packages/extract", "sample-extract"),
        )
    }
    (root / "release-please-config.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "crawlutron"\nversion = "0.6.0"\n'
        f'dependencies = ["sample-core{pin}", "sample-extract{pin}"]\n'
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n',
        encoding="utf-8",
    )
    (root / "packages/core/pyproject.toml").write_text(
        f'[project]\nname = "sample-core"\nversion = "0.6.0"\ndependencies = ["sample-extract{pin}"]\n',
        encoding="utf-8",
    )
    (root / "packages/extract/pyproject.toml").write_text(
        '[project]\nname = "sample-extract"\nversion = "0.6.0"\ndependencies = []\n',
        encoding="utf-8",
    )
    (root / "SECURITY.md").write_text(
        "# Security Policy\n\n<!-- SUPPORTED_VERSIONS:BEGIN -->\n"
        "| Version | Supported     |\n|---------|---------------|\n"
        f"| {security_line}.x   | Yes (current) |\n| < {security_line}   | No            |\n"
        "<!-- SUPPORTED_VERSIONS:END -->\n",
        encoding="utf-8",
    )


def test_check_names_every_stale_file_and_render_clears_it(tmp_path: Path) -> None:
    """A bumped manifest reddens check on pins and table; render returns quiet."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    stale = {path.relative_to(tmp_path).as_posix() for path in render_release_pins.check(tmp_path)}
    assert stale == {"pyproject.toml", "packages/core/pyproject.toml", "SECURITY.md"}
    written = {path.relative_to(tmp_path).as_posix() for path in render_release_pins.render(tmp_path)}
    assert written == stale
    assert render_release_pins.check(tmp_path) == []
    root_manifest = read_file_text(tmp_path / "pyproject.toml")
    assert '"sample-core>=0.6.0"' in root_manifest
    assert '"sample-extract>=0.6.0"' in root_manifest
    security = read_file_text(tmp_path / "SECURITY.md")
    assert "| 0.6.x   | Yes (current) |" in security
    assert "| < 0.6   | No            |" in security


def test_render_never_bumps_a_declared_member_version(tmp_path: Path) -> None:
    """release-please owns project.version; the render rewrites pins only."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    render_release_pins.render(tmp_path)
    member = read_file_text(tmp_path / "packages/core/pyproject.toml")
    assert 'version = "0.6.0"' in member
    assert '"sample-extract>=0.6.0"' in member


def test_an_unrenderable_internal_pin_is_refused_loudly(tmp_path: Path) -> None:
    """A ~= internal pin cannot be rendered; check raises instead of going quiet."""
    _write_tree(tmp_path, pin="~=0.5.0", security_line="0.6")
    with pytest.raises(ValueError, match="not a >=/== pin"):
        render_release_pins.check(tmp_path)


def _plant_member(root: Path, path: str, name: str, version: str, pin: str) -> None:
    """One package directory with a manifest and one internal pin."""
    (root / path).mkdir(parents=True, exist_ok=True)
    (root / path / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\ndependencies = ["sample-core{pin}"]\n',
        encoding="utf-8",
    )


def _register_member(root: Path, path: str, name: str) -> None:
    """Add one path to the manifest and config, leaving the workspace glob alone."""
    manifest = json.loads(read_file_text(root / ".release-please-manifest.json"))
    manifest[path] = "0.6.0"
    (root / ".release-please-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    config = json.loads(read_file_text(root / "release-please-config.json"))
    config["packages"][path] = {"package-name": name}
    (root / "release-please-config.json").write_text(json.dumps(config), encoding="utf-8")


def test_a_package_dir_the_workspace_does_not_declare_is_never_rendered(tmp_path: Path) -> None:
    """Kills the mutant that walks the manifest keys: it renders `apps/ghost`, unowned."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    _plant_member(tmp_path, "apps/ghost", "sample-ghost", "0.6.0", ">=0.5.0")
    _register_member(tmp_path, "apps/ghost", "sample-ghost")
    with pytest.raises(ValueError, match="workspace members"):
        render_release_pins.check(tmp_path)


def test_a_workspace_member_missing_from_the_manifest_is_refused_not_skipped(tmp_path: Path) -> None:
    """Kills the mutant that iterates the manifest: a new glob member is silently skipped."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    _plant_member(tmp_path, "packages/probe", "sample-probe", "0.6.0", ">=0.5.0")
    with pytest.raises(ValueError, match="workspace members"):
        render_release_pins.check(tmp_path)


def test_a_config_missing_a_workspace_member_is_refused_loudly(tmp_path: Path) -> None:
    """Kills the mutant that trusts the config: a member it omits would never be rendered."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    config = json.loads(read_file_text(tmp_path / "release-please-config.json"))
    del config["packages"]["packages/extract"]
    (tmp_path / "release-please-config.json").write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="release-please-config.json does not name"):
        render_release_pins.check(tmp_path)


def test_an_undeclared_workspace_member_is_reported_before_any_file_is_touched(tmp_path: Path) -> None:
    """Kills the mutant that renders first and refuses later: nothing is written."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    _plant_member(tmp_path, "packages/probe", "sample-probe", "0.6.0", ">=0.5.0")
    before = read_file_text(tmp_path / "pyproject.toml")
    with pytest.raises(ValueError, match="workspace members"):
        render_release_pins.render(tmp_path)
    assert read_file_text(tmp_path / "pyproject.toml") == before


def test_check_prints_the_drift_verdict_and_a_crash_never_prints_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A crash and drift both exit 1: only the verdict string separates them."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    monkeypatch.setattr(render_release_pins, "_REPO_ROOT", tmp_path)
    assert render_release_pins.main(["--check"]) == 1
    drift = capsys.readouterr().out
    assert render_release_pins.DRIFT_VERDICT in drift
    assert "packages/core/pyproject.toml" in drift
    render_release_pins.render(tmp_path)
    capsys.readouterr()
    assert render_release_pins.main(["--check"]) == 0
    assert render_release_pins.DRIFT_VERDICT not in capsys.readouterr().out
    _write_tree(tmp_path, pin="~=0.5.0", security_line="0.6")
    capsys.readouterr()
    with pytest.raises(ValueError, match="not a >=/== pin"):
        render_release_pins.main(["--check"])
    assert render_release_pins.DRIFT_VERDICT not in capsys.readouterr().out


def test_the_live_tree_is_already_coherent() -> None:
    """On-branch bytes match the render, so the release PR starts from quiet."""
    assert render_release_pins.check(REPO_ROOT) == []


def test_the_release_workflow_renders_before_it_relocks() -> None:
    """The uv-lock refresh runs the render first, on the release PR branch."""
    runs = read_file_text(_WORKFLOW)
    assert "python3 -m scripts.render_release_pins" in runs
    assert runs.index("scripts.render_release_pins") < runs.index("uv lock")
