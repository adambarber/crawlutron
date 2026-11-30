"""Bite: per-event single-component selection fails closed on ambiguity."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from scripts.release._common import released, selected_component
from tests._release_git import git_env

ROOT_MANIFEST = (
    '[project]\nname = "crawlutron"\nversion = "1.2.3"\n\n[tool.uv.workspace]\nmembers = ["packages/*"]\n'
)
MEMBER_MANIFEST = '[project]\nname = "alpha"\nversion = "1.2.3"\n'
ROOT_TAG = "crawlutron-v1.2.3"
MEMBER_TAG = "alpha-v1.2.3"


def _git(root: Path, *argv: str) -> None:
    git = shutil.which("git")
    assert git is not None, "git must be on PATH to build the election fixture"
    environment = git_env()
    subprocess.run(
        [git, "-c", "user.name=bite", "-c", "user.email=bite@example.invalid", *argv],
        cwd=str(root),
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )


def _tagged_at_one_commit(tmp_path: Path) -> Path:
    """A disposable repo where the root and a member tag point at one commit."""
    root = tmp_path / "election"
    (root / "packages" / "alpha").mkdir(parents=True)
    (root / "pyproject.toml").write_text(ROOT_MANIFEST, encoding="utf-8")
    (root / "packages" / "alpha" / "pyproject.toml").write_text(MEMBER_MANIFEST, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "release")
    _git(root, "tag", MEMBER_TAG)
    _git(root, "tag", ROOT_TAG)
    return root


def test_selected_component_fails_closed_on_ambiguous_multi_tag(tmp_path: Path):
    """Two tags at one commit with no explicit tag: fail closed (None)."""
    root = _tagged_at_one_commit(tmp_path)
    entries = released(root)
    assert {e["name"] for e in entries} == {"crawlutron", "alpha"}
    assert selected_component(entries) is None


def test_selected_component_explicit_tag_selects_its_entry(tmp_path: Path):
    """An explicit tag selects exactly its entry from a multi-entry roster."""
    root = _tagged_at_one_commit(tmp_path)
    entries = released(root)
    assert selected_component(entries, ROOT_TAG) is not None
    assert selected_component(entries, MEMBER_TAG) is not None
    assert selected_component(entries, "nonexistent-v1.0.0") is None


def test_selected_component_explicit_prefix_of_a_tag_selects_nothing(tmp_path: Path):
    """A strict prefix of a real tag matches nothing: exact tag-match only."""
    root = _tagged_at_one_commit(tmp_path)
    entries = released(root)
    prefix = ROOT_TAG[:-2]  # "crawlutron-v1.2": a real tag's prefix, never itself a tag
    assert prefix not in {e["tag"] for e in entries}
    assert selected_component(entries, prefix) is None


def test_selected_component_cannot_publish_sibling(tmp_path: Path):
    """Prove a two-component run cannot publish the sibling: each tag selects only itself."""
    root = _tagged_at_one_commit(tmp_path)
    entries = released(root)
    root_selected = selected_component(entries, ROOT_TAG)
    assert root_selected is not None
    assert root_selected["name"] == "crawlutron"
    member_selected = selected_component(entries, MEMBER_TAG)
    assert member_selected is not None
    assert member_selected["name"] == "alpha"
    # The root tag never yields the member, and vice versa
    assert root_selected["name"] != "alpha"
    assert member_selected["name"] != "crawlutron"
