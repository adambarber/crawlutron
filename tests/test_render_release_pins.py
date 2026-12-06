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
    (root / "packages/core").mkdir(parents=True)
    (root / "packages/extract").mkdir(parents=True)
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
        f'dependencies = ["sample-core{pin}", "sample-extract{pin}"]\n',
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


def test_the_live_tree_is_already_coherent() -> None:
    """On-branch bytes match the render, so the release PR starts from quiet."""
    assert render_release_pins.check(REPO_ROOT) == []


def test_the_release_workflow_renders_before_it_relocks() -> None:
    """The uv-lock refresh runs the render first, on the release PR branch."""
    runs = read_file_text(_WORKFLOW)
    assert "python3 -m scripts.render_release_pins" in runs
    assert runs.index("scripts.render_release_pins") < runs.index("uv lock")
