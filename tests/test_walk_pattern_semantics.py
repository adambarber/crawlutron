"""``**`` crosses directories; ``*`` stays within one segment, at any depth.

``Path.match`` treats ``*`` as one segment, so the walk filter silently lost nested files
that ``git ls-files`` listed -- the shell surface went blind below ``scripts/`` (#2009).
"""

from __future__ import annotations

from pathlib import Path

from tests._walk_primitives import discovered_files

#: One flat file, one script at the top of scripts/, and scripts nested two and three deep.
TREE = (
    "docs/notes.txt",
    "scripts/gate",
    "scripts/tools/nested.sh",
    "scripts/tools/deeper/run.sh",
)


def _tree(root: Path) -> Path:
    """A scratch directory holding one empty file per :data:`TREE` entry."""
    for name in TREE:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    return root


def _relative(root: Path, paths: tuple[Path, ...]) -> list[str]:
    """The repo-relative labels of one discovery result, sorted as the door sorts them."""
    return [path.relative_to(root).as_posix() for path in paths]


def test_the_recursive_pattern_reaches_every_depth(tmp_path: Path) -> None:
    """Kills the shallow-filter mutant: ``**`` must return a file two directories down."""
    root = _tree(tmp_path)
    assert _relative(root, discovered_files(root, "scripts/**")) == [
        "scripts/gate",
        "scripts/tools/deeper/run.sh",
        "scripts/tools/nested.sh",
    ]


def test_a_leading_recursive_pattern_crosses_directories(tmp_path: Path) -> None:
    """Kills the trailing-only mutant: ``**`` ahead of the name still reaches two deep."""
    root = _tree(tmp_path)
    assert _relative(root, discovered_files(root, "**/nested.sh")) == ["scripts/tools/nested.sh"]


def test_a_medial_recursive_pattern_crosses_directories(tmp_path: Path) -> None:
    """Kills the trailing-only mutant: ``**`` between segments still reaches two deep."""
    root = _tree(tmp_path)
    assert _relative(root, discovered_files(root, "scripts/**/run.sh")) == ["scripts/tools/deeper/run.sh"]


def test_a_single_star_stays_inside_its_segment(tmp_path: Path) -> None:
    """Kills the over-broad mutant: one ``*`` selects the top level and never a nested file."""
    root = _tree(tmp_path)
    assert _relative(root, discovered_files(root, "scripts/*")) == ["scripts/gate"]


def test_a_bare_name_matches_at_any_depth(tmp_path: Path) -> None:
    """The slashless form is unchanged: a bare pattern matches the basename anywhere."""
    root = _tree(tmp_path)
    assert _relative(root, discovered_files(root, "*.sh")) == [
        "scripts/tools/deeper/run.sh",
        "scripts/tools/nested.sh",
    ]


def test_an_exact_slash_path_names_one_file(tmp_path: Path) -> None:
    """A literal repo-relative path still selects exactly that file and nothing beside it."""
    root = _tree(tmp_path)
    assert _relative(root, discovered_files(root, "scripts/tools/nested.sh")) == ["scripts/tools/nested.sh"]


def test_a_pattern_with_more_segments_matches_nothing(tmp_path: Path) -> None:
    """A pattern deeper than any path is an empty answer, not a prefix match."""
    root = _tree(tmp_path)
    assert discovered_files(root, "docs/notes.txt/inner") == ()
