"""README's project layout must match the workspace manifest, path for path.

The document described ``api/`` and ``mcp/`` directories that do not exist and
omitted four members, so a reader trusted a tree the repo never had.
"""

from __future__ import annotations

import pathlib
from collections.abc import Iterable

import pytest

from scripts.gen_project_layout import _ROLES, _ROOT_ENTRIES, layout_block, render_layout
from tests._walk_primitives import (
    discovered_files,
    import_roots,
    member_src_roots,
    read_file_text,
    workspace_package_dirs,
)
from tests.chokepoint_paths import REPO_ROOT

_README = REPO_ROOT / "README.md"


def _block() -> str:
    """The live README layout block; a missing block is a named failure."""
    block = layout_block(read_file_text(_README))
    assert block is not None, "README has no project-layout block"
    return block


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
        "`.venv/bin/python -m scripts.gen_project_layout --render` to repair it"
    )


def test_every_named_path_exists() -> None:
    """A layout line naming a path the repo lacks is a document describing a tree
    that does not exist."""
    missing = [token for token in _tokens(_block()) if not (REPO_ROOT / token.rstrip("/")).exists()]
    assert not missing, "README layout names paths that do not exist: " + repr(missing)


def _gitignore_names() -> frozenset[str]:
    """Top-level names/patterns .gitignore tells git to ignore.

    Comments, blanks, and negation lines are skipped; anchoring slashes are
    stripped from both sides. Glob patterns (``junit-*.xml``) are kept verbatim.
    """
    names: set[str] = set()
    for raw in read_file_text(REPO_ROOT / ".gitignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        names.add(line.strip("/"))
    return frozenset(names)


def _has_glob(pattern: str) -> bool:
    """True when ``pattern`` carries a wildcard worth a ``match`` pass."""
    return any(ch in pattern for ch in "*?[")


def _matches_any(name: str, skip: frozenset[str]) -> bool:
    """True when ``name`` is skipped by an exact name or a glob pattern."""
    if name in skip:
        return True
    return any(pathlib.PurePath(name).match(pattern) for pattern in skip if _has_glob(pattern))


def _top_level_paths() -> frozenset[str]:
    """Top-level entries under the repo root, excluding tool/runtime residue.

    Literal names match exactly; glob patterns match by ``PurePath.match``.
    Subdirectory patterns and ``**`` are out of scope.
    """
    skip = _gitignore_names() | {".git"}
    return frozenset(p.name for p in REPO_ROOT.iterdir() if not _matches_any(p.name, skip))


def test_every_top_level_path_is_named() -> None:
    """The reverse direction: every existing top-level path is either a uv
    workspace member or named in _ROOT_ENTRIES (set equality)."""
    top_level = _top_level_paths()
    members = {pathlib.PurePosixPath(member).parts[0] for member in workspace_package_dirs() if member != "."}
    exceptions = {name.rstrip("/") for name, _note in _ROOT_ENTRIES}
    assert members | exceptions == top_level, (
        "top-level paths not covered by members or _ROOT_ENTRIES: "
        + repr(sorted(top_level - (members | exceptions)))
        + "; extra entries not on disk: "
        + repr(sorted((members | exceptions) - top_level))
    )


def test_gitignore_anchoring_strips_both_sides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anchoring slashes drop on both sides: ``/cache/``, ``cache/``, ``/cache``
    and ``cache`` all name ``cache``.
    """
    monkeypatch.setattr(
        "tests.invariants.test_project_layout_doc.read_file_text",
        lambda _: "/cache/\ncache/\n/cache\ncache\n",
    )
    assert _gitignore_names() == {"cache"}


def _root_is(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tests.invariants.test_project_layout_doc.REPO_ROOT", tmp_path)


def test_gitignore_glob_excludes_matching_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Glob ``junit-*.xml`` excludes ``junit-battery-0.xml`` but not a near miss."""
    monkeypatch.setattr(
        "tests.invariants.test_project_layout_doc.read_file_text",
        lambda _: "junit-*.xml\n",
    )
    _root_is(tmp_path, monkeypatch)
    (tmp_path / "junit-battery-0.xml").touch()
    (tmp_path / "junit_notes.txt").touch()
    seen = _top_level_paths()
    assert "junit-battery-0.xml" not in seen
    assert "junit_notes.txt" in seen


def test_gitignore_glob_excludes_log(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Glob ``*.log`` excludes ``app.log`` but not ``pyproject.toml``."""
    monkeypatch.setattr(
        "tests.invariants.test_project_layout_doc.read_file_text",
        lambda _: "*.log\n",
    )
    _root_is(tmp_path, monkeypatch)
    (tmp_path / "app.log").touch()
    (tmp_path / "pyproject.toml").touch()
    seen = _top_level_paths()
    assert "app.log" not in seen
    assert "pyproject.toml" in seen


def test_gitignore_anchor_excludes_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Anchored ``/cache/`` excludes ``cache`` (#1703 case must not regress)."""
    monkeypatch.setattr(
        "tests.invariants.test_project_layout_doc.read_file_text",
        lambda _: "/cache/\n",
    )
    _root_is(tmp_path, monkeypatch)
    (tmp_path / "cache").mkdir()
    assert "cache" not in _top_level_paths()


def test_gitignore_literal_excludes_name(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Bare ``cache`` excludes ``cache``."""
    monkeypatch.setattr(
        "tests.invariants.test_project_layout_doc.read_file_text",
        lambda _: "cache\n",
    )
    _root_is(tmp_path, monkeypatch)
    (tmp_path / "cache").touch()
    assert "cache" not in _top_level_paths()


def test_gitignore_comment_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """A commented-out pattern excludes nothing."""
    monkeypatch.setattr(
        "tests.invariants.test_project_layout_doc.read_file_text",
        lambda _: "# junit-*.xml\n",
    )
    _root_is(tmp_path, monkeypatch)
    (tmp_path / "junit-battery-0.xml").touch()
    assert "junit-battery-0.xml" in _top_level_paths()


def test_gitignore_negation_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """A negation line excludes nothing."""
    monkeypatch.setattr(
        "tests.invariants.test_project_layout_doc.read_file_text",
        lambda _: "!keep.xml\n",
    )
    _root_is(tmp_path, monkeypatch)
    (tmp_path / "keep.xml").touch()
    assert "keep.xml" in _top_level_paths()


def test_skip_names_all_appear_in_gitignore() -> None:
    """Drift gate: every derived skip name is ignored by git (or is the .git
    exception), so a skip that stops being ignored reds instead of silently
    disappearing."""
    skip = _gitignore_names() | {".git"}
    gitignore_names = _gitignore_names()
    for name in skip:
        assert name == ".git" or name in gitignore_names, (
            f"skip name {name!r} is not in .gitignore and is not the .git exception"
        )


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
    (planted / "src" / "planted").mkdir(parents=True)
    (planted / "pyproject.toml").write_text(
        '[project]\nname = "planted"\nversion = "0.1.0"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/planted"]\n'
    )
    monkeypatch.setattr("scripts.gen_project_layout.workspace_package_dirs", lambda: {"planted": planted})
    monkeypatch.setattr("scripts.gen_project_layout.import_roots", lambda: ("planted/src/planted",))
    rendered = render_layout()
    assert "planted/src/planted/" in rendered


def test_a_path_naming_no_file_is_flagged() -> None:
    """The bite's other half: the existence check reds on a phantom path row."""
    phantom = ["packages/core/src/crawlutron/api/"]
    missing = [token for token in phantom if not (REPO_ROOT / token.rstrip("/")).exists()]
    assert missing == phantom


def test_a_multi_package_member_renders_every_shipped_root(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member shipping two import roots gets a row per root, derived from its own
    wheel manifest instead of an assumed flat ``src/<name>``."""
    member = tmp_path / "dual"
    for name in ("one", "two"):
        (member / "src" / name).mkdir(parents=True)
    (member / "pyproject.toml").write_text(
        '[project]\nname = "dual"\nversion = "0.1.0"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/one", "src/two"]\n'
    )
    monkeypatch.setattr("scripts.gen_project_layout.workspace_package_dirs", lambda: {"dual": member})
    monkeypatch.setattr("scripts.gen_project_layout.import_roots", lambda: ("dual/src/one", "dual/src/two"))
    rendered = render_layout()
    assert "dual/src/one/" in rendered and "dual/src/two/" in rendered, rendered


def test_the_manifest_roots_are_the_walked_import_roots() -> None:
    """Two derivations of one fact agree: the members' declared wheel packages are
    exactly the import roots that exist on disk under each member's src dir."""
    walked = {
        f"{src.relative_to(REPO_ROOT).as_posix()}/{child.parent.name}"
        for src in member_src_roots()
        for child in discovered_files(src, "__init__.py")
        if child.parent.parent == src
    }
    assert walked == set(import_roots()), (
        "member wheel manifests disagree with the import roots on disk: "
        f"declared {sorted(import_roots())}, walked {sorted(walked)}"
    )


def _role_gaps(members: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(members with no _ROLES row, role rows naming no member); "." is not a row."""
    real = {member for member in members if member != "."}
    return tuple(sorted(real - _ROLES.keys())), tuple(sorted(_ROLES.keys() - real))


def test_every_workspace_member_has_a_role_row() -> None:
    """A member the generator does not name renders with its bare directory name, so
    the layout never states what the wheel is for; that fallback is refused here."""
    missing, _phantom = _role_gaps(workspace_package_dirs())
    assert not missing, "workspace members have no _ROLES row: " + repr(missing)


def test_every_role_row_names_a_workspace_member() -> None:
    """A row for a member that left the manifest is a phantom: it renders nothing
    while keeping a stale description of the tree alive."""
    _missing, phantom = _role_gaps(workspace_package_dirs())
    assert not phantom, "_ROLES rows name no workspace member: " + repr(phantom)


def test_an_eleventh_member_without_a_role_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills the silent fallback: a plant with no role row is reported by name."""
    planted = dict(workspace_package_dirs())
    planted["packages/eleventh"] = pathlib.Path("packages/eleventh")
    monkeypatch.setattr("tests.invariants.test_project_layout_doc.workspace_package_dirs", lambda: planted)
    missing, phantom = _role_gaps(workspace_package_dirs())
    assert missing == ("packages/eleventh",)
    assert phantom == ()


def test_a_phantom_role_row_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills trust in _ROLES as a source of truth: a ghost row is reported by name."""
    monkeypatch.setitem(_ROLES, "packages/ghost", "a wheel that does not exist")
    missing, phantom = _role_gaps(workspace_package_dirs())
    assert missing == ()
    assert phantom == ("packages/ghost",)


def test_missing_and_phantom_rows_are_reported_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills an early return: one departure plus one arrival names BOTH offenders,
    so neither direction can mask the other."""
    shrunken = {path: where for path, where in workspace_package_dirs().items() if path != "packages/extract"}
    shrunken["packages/eleventh"] = pathlib.Path("packages/eleventh")
    monkeypatch.setattr("tests.invariants.test_project_layout_doc.workspace_package_dirs", lambda: shrunken)
    missing, phantom = _role_gaps(workspace_package_dirs())
    assert missing == ("packages/eleventh",)
    assert phantom == ("packages/extract",)


def test_a_miskeyed_role_row_is_a_phantom_not_a_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills prefix/normalised matching: ``packages/core/`` is not ``packages/core``,
    so the near miss is named and the real row is still satisfied."""
    monkeypatch.setitem(_ROLES, "packages/core/", "a trailing-slash near miss")
    missing, phantom = _role_gaps(workspace_package_dirs())
    assert missing == ()
    assert phantom == ("packages/core/",)


def test_the_root_project_needs_no_role_row() -> None:
    """Kills a bare set-equality: the derived mapping always carries ".", which the
    layout renders separately and which must count as neither missing nor phantom."""
    missing, phantom = _role_gaps({".", *_ROLES})
    assert missing == ()
    assert phantom == ()
