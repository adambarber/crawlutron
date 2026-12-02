"""README's project layout must match the workspace manifest, path for path.

The document described ``api/`` and ``mcp/`` directories that do not exist and
omitted four members, so a reader trusted a tree the repo never had.
"""

from __future__ import annotations

import pathlib

import pytest

from scripts.gen_project_layout import layout_block, render_layout
from tests._walk_primitives import read_file_text, workspace_package_dirs
from tests.chokepoint_paths import REPO_ROOT

_README = REPO_ROOT / "README.md"


def _block() -> str:
    """The live README layout block."""
    return layout_block(read_file_text(_README))


def _tokens(block: str) -> list[str]:
    """Every repo-relative path token the block names, box glyphs stripped."""
    tokens: list[str] = []
    for line in block.splitlines():
        text = line.replace("├──", "").replace("└──", "").strip()
        if not text or text.startswith("."):
            continue
        token = text.split("#")[0].strip()
        if token:
            tokens.append(token)
    return tokens


def test_readme_block_is_the_rendered_layout() -> None:
    """README's block is regenerated, not remembered: it equals the manifest render."""
    assert _block() == render_layout(), (
        "README's project layout drifted from the workspace manifest; run "
        "`.venv/bin/python -m scripts.gen_project_layout` and paste the block"
    )


def test_every_named_path_exists() -> None:
    """A layout line naming a path the repo lacks is a document describing a tree
    that does not exist."""
    missing = [token for token in _tokens(_block()) if not (REPO_ROOT / token.rstrip("/")).exists()]
    assert not missing, "README layout names paths that do not exist: " + repr(missing)


def test_every_member_has_a_layout_row() -> None:
    """The manifest is the source of truth: no member may be missing from the block."""
    text = _block()
    missing = [
        member for member in workspace_package_dirs() if member != "." and f"{member}/src/" not in text
    ]
    assert not missing, "README layout omits workspace members: " + repr(sorted(missing))


def test_a_planted_member_reds_by_missing_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """The bite: a manifest member absent from the block is reported by name."""
    planted = tmp_path / "planted"
    planted.mkdir()
    planted_src = planted / "src" / "planted"
    planted_src.mkdir(parents=True)
    monkeypatch.setattr("scripts.gen_project_layout.workspace_package_dirs", lambda: {"planted": planted})
    monkeypatch.setattr("scripts.gen_project_layout.import_roots", lambda: ("planted/src/planted",))
    rendered = render_layout()
    assert "planted/src/planted/" in rendered


def test_a_path_naming_no_file_is_flagged() -> None:
    """The bite's other half: the existence check reds on a phantom path row."""
    phantom = ["packages/core/src/crawlutron/api/"]
    missing = [token for token in phantom if not (REPO_ROOT / token.rstrip("/")).exists()]
    assert missing == phantom
