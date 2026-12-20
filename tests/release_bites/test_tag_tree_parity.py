"""Bite: a release tag must name the commit that is actually checked out."""

from __future__ import annotations

from pathlib import Path

from tests.chokepoint_paths import REPO_ROOT
from tests.release._test_base import _run_script
from tests.release_bites.conftest import commit_seed, git_in

EXPECTED_REFUSAL = "release tag does not point at HEAD: refusing to emit roster"
OLD_TAG = "crawlutron-v0.3.0"
MANIFEST = '[project]\nname = "crawlutron"\nversion = "0.3.0"\n'


def test_tag_pointing_at_another_commit_refuses_the_roster(scripts_tree: Path, tmp_path: Path) -> None:
    """A tag on an older commit than HEAD refuses instead of emitting a roster."""
    root = scripts_tree
    (root / "pyproject.toml").write_text(MANIFEST, encoding="utf-8")
    commit_seed(root, "tagged release")
    git_in(root, "tag", OLD_TAG)
    (root / "later").write_text("unrelated tree\n", encoding="utf-8")
    git_in(root, "add", "-A")
    git_in(root, "commit", "-q", "-m", "later commit")

    output = tmp_path / "github_output"
    result = _run_script(
        REPO_ROOT / "scripts" / "release" / "emit_roster.py",
        {"RELEASE_TAG": OLD_TAG, "GITHUB_OUTPUT": str(output)},
        cwd=root,
    )

    assert result.returncode == 4, result.stdout + result.stderr
    assert EXPECTED_REFUSAL in result.stderr
    assert not output.exists()
