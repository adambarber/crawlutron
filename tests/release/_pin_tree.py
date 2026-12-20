"""Shared release-manifest tree fixtures for the pin and metadata renderer tests."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from scripts import render_release_pins
from tests._walk_primitives import read_file_text
from utils.paths import file_bytes

CLASSIFIERS = (
    "Development Status :: 4 - Beta",
    "Programming Language :: Python :: 3.12",
)
URLS = (
    ("Homepage", "https://example.invalid/sample"),
    ("Issues", "https://example.invalid/sample/issues"),
)
CLASSIFIER_BLOCK = (
    "classifiers = [\n"
    '    "Development Status :: 4 - Beta",\n'
    '    "Programming Language :: Python :: 3.12",\n'
    "]\n"
)
URLS_BLOCK = (
    "[project.urls]\n"
    'Homepage = "https://example.invalid/sample"\n'
    'Issues = "https://example.invalid/sample/issues"\n'
)
MEMBER_WITHOUT_METADATA = '[project]\nname = "sample-extract"\nversion = "0.6.0"\ndependencies = []\n'


def member_text_without_metadata() -> str:
    """A member manifest carrying no classifiers or urls block."""
    return MEMBER_WITHOUT_METADATA


def root_manifest(
    pin: str,
    *,
    classifiers_block: str = CLASSIFIER_BLOCK,
    urls_block: str = URLS_BLOCK,
) -> str:
    """The root workspace manifest with the shared metadata blocks under test."""
    return (
        '[project]\nname = "crawlutron"\nversion = "0.6.0"\n'
        f"{classifiers_block}"
        f'dependencies = ["sample-core{pin}", "sample-extract{pin}"]\n'
        f"{urls_block}"
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n'
    )


def write_tree(root: Path, *, pin: str, security_line: str) -> None:
    """A coherent release tree whose pins and table are still at the previous version."""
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
    (root / "pyproject.toml").write_text(root_manifest(pin), encoding="utf-8")
    (root / "packages/core/pyproject.toml").write_text(
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        f'dependencies = ["sample-extract{pin}"]\n'
        f"{URLS_BLOCK}",
        encoding="utf-8",
    )
    (root / "packages/extract/pyproject.toml").write_text(
        '[project]\nname = "sample-extract"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        "dependencies = []\n"
        f"{URLS_BLOCK}",
        encoding="utf-8",
    )
    (root / "SECURITY.md").write_text(
        "# Security Policy\n\n<!-- SUPPORTED_VERSIONS:BEGIN -->\n"
        "| Version | Supported     |\n|---------|---------------|\n"
        f"| {security_line}.x   | Yes (current) |\n| < {security_line}   | No            |\n"
        "<!-- SUPPORTED_VERSIONS:END -->\n",
        encoding="utf-8",
    )


def project(path: Path) -> dict[str, object]:
    """One manifest's parsed [project] table."""
    table = tomllib.loads(read_file_text(path))["project"]
    assert isinstance(table, dict)
    return {str(key): value for key, value in table.items()}


def written(root: Path) -> set[str]:
    """The repo-relative paths whose rendered bytes differ in this tree."""
    return {path.relative_to(root).as_posix() for path in render_release_pins.render(root)}


def assert_matches_root(path: Path, root_project: dict[str, object]) -> None:
    """A member manifest carries the root classifiers and urls after rendering."""
    rendered = project(path)
    assert rendered["classifiers"] == root_project["classifiers"]
    assert rendered["urls"] == root_project["urls"]


def plant_member(root: Path, path: str, name: str, version: str, pin: str) -> None:
    """One package directory with a manifest and one internal pin."""
    (root / path).mkdir(parents=True, exist_ok=True)
    (root / path / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\ndependencies = ["sample-core{pin}"]\n',
        encoding="utf-8",
    )


def register_member(root: Path, path: str, name: str) -> None:
    """Add one path to the manifest and config, leaving the workspace glob alone."""
    manifest = json.loads(read_file_text(root / ".release-please-manifest.json"))
    manifest[path] = "0.6.0"
    (root / ".release-please-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    config = json.loads(read_file_text(root / "release-please-config.json"))
    config["packages"][path] = {"package-name": name}
    (root / "release-please-config.json").write_text(json.dumps(config), encoding="utf-8")


def stage_owned_override(root: Path, relative: str, text: str) -> Path:
    """Stand up a coherent release tree, then overwrite one owned file's exact bytes."""
    write_tree(root, pin=">=0.6.0", security_line="0.6")
    target = root / relative
    target.write_bytes(text.encode("utf-8"))
    return target


def render_one_owned(root: Path, relative: str) -> bytes:
    """Render one changed owned path, assert it goes idle afterward, and return its bytes."""
    assert {path.relative_to(root).as_posix() for path in render_release_pins.check(root)} == {relative}
    written = {path.relative_to(root).as_posix() for path in render_release_pins.render(root)}
    assert written == {relative}
    result = file_bytes(root / relative)
    assert render_release_pins.check(root) == []
    assert render_release_pins.render(root) == []
    assert file_bytes(root / relative) == result
    return result
