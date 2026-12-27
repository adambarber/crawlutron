"""Every consumed browser knob is documented, and every documented knob is consumed."""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import app_trees, class_defs, file_tree, nodes_of, string_literals
from tests.invariants._env_knobs import (
    _KNOB_PATTERN,
    _consumed_knobs,
    _dockerfile_knobs,
    _environment_reader_reference,
    _image_dockerfiles,
    documented_env_values,
)
from tests.invariants._shared import _relative_app_path
from tests.property_registry import Property


def _documented_browser_knobs(root: pathlib.Path = REPO_ROOT) -> set[str] | None:
    env_path = root / ".env.example"
    readme_path = root / "README.md"
    if not env_path.exists() or not readme_path.exists():
        return None
    env_names = set(documented_env_values(env_path.read_text(encoding="utf-8")))
    readme_names = set(_KNOB_PATTERN.findall(readme_path.read_text(encoding="utf-8")))
    return {name for name in env_names | readme_names if not name.endswith("_")}


def _settings_fields() -> set[str]:
    tree = file_tree("packages/core/src/crawlutron/config/settings.py")[1]
    for node in class_defs(tree):
        if node.name == "CrawlerSettings":
            return {
                item.target.id
                for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            }
    return set()


def _production_browser_knob_references() -> set[str]:
    references: set[str] = set()
    fields = _settings_fields()
    field_knobs = {f"CRAWLUTRON_{field.upper()}": field for field in fields}
    for path, tree in app_trees(exclude=frozenset()):
        for node in nodes_of(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                environment = _environment_reader_reference(tree, node)
                if environment is not None:
                    references.add(environment)
            if (
                isinstance(node, ast.Attribute)
                and _relative_app_path(path) != "packages/core/src/crawlutron/config/settings.py"
            ):
                conventional = f"CRAWLUTRON_{node.attr.upper()}"
                if conventional in field_knobs:
                    references.add(conventional)
    # Scripts are consumption too (probe_session.py reads the probe knobs);
    # a knob a script reads is live for operators the same way.
    references |= _script_and_dockerfile_consumption()
    return references


def _script_and_dockerfile_consumption() -> set[str]:
    from tests.invariants._env_knobs import _consumed_knobs as _base
    from tests.invariants._env_knobs import _consumed_knobs_script_wide

    return _consumed_knobs_script_wide() - _base()


def _documented_knob_offenders(
    documented: set[str] | None,
    references: set[str],
) -> list[str]:
    if documented is None:
        return ["documented knob source could not be located"]
    if not documented:
        return ["no documented CRAWLUTRON knobs were found"]
    return [f"{name} has no production consumer" for name in sorted(documented - references)]


def _resolved_env_reader_offenders(tree: ast.AST, path: pathlib.Path, prop: Property) -> list[str]:
    references: set[str] = set()
    for node in string_literals(tree):
        if isinstance(node.value, str):
            environment = _environment_reader_reference(tree, node)
            if environment is not None:
                references.add(environment)
    return _documented_knob_offenders(
        {"CRAWLUTRON_LAZY_SCROLL_STEPS"},
        references,
    )


def _undocumented_knob_offenders() -> list[str]:
    """The reverse of ``_documented_knob_offenders``.

    The forward guard misses a knob the code reads but an operator can't find;
    this catches the real-but-undocumented set.
    """
    documented = _documented_browser_knobs()
    if documented is None:
        return ["documented knob source could not be located"]
    return [
        f"{name} is read from the environment but never documented"
        for name in sorted(_consumed_knobs() - documented)
    ]


def _git(root: pathlib.Path, *argv: str) -> None:
    """Run one git command in ``root``, refusing a non-zero exit."""
    identity = ("-c", "user.name=knob-probe", "-c", "user.email=knob-probe@example.invalid")
    completed = run_cmd(["git", *identity, *argv], cwd=root, env=git_env())
    assert completed.returncode == 0, completed.stderr


def _git_tracked_tree(root: pathlib.Path, relative: str = "apps/service/Dockerfile") -> pathlib.Path:
    """A scratch tree carrying a real ``.git``, so discovery takes its git branch."""
    tracked = root / relative
    tracked.parent.mkdir(parents=True)
    tracked.write_text('CMD ["crawlutron-service"]\n', encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "image")
    return tracked


def test_the_image_walk_reads_the_git_branch_at_nested_depth(tmp_path: pathlib.Path) -> None:
    """The repository's branch is ``git ls-files``; slashless patterns translate to a recursive glob.

    ``tmp_path`` carries a real ``.git`` so this is not the filesystem walk: the bare name must
    reach the nested tracked image through the git branch, not shrink the set silently.
    """
    image = _git_tracked_tree(tmp_path)
    assert _image_dockerfiles(tmp_path) == (image,)
    assert discovered_files(tmp_path, "Dockerfile") == (image,), "bare name must reach a nested image"


def test_the_image_walk_refuses_an_empty_result(tmp_path: pathlib.Path) -> None:
    """No tracked image is a gate defect: the knob union would empty out and still pass."""
    (tmp_path / "README.md").write_text("no image here\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "readme")
    with pytest.raises(AssertionError, match="no tracked image definition"):
        _image_dockerfiles(tmp_path)


def test_the_dockerfile_walk_ignores_a_stale_sibling_workspace(tmp_path: pathlib.Path) -> None:
    """A stale copy in a sibling workspace must not stand in for a real consumer.

    The walk runs from the repository root, which also holds every hardstand workspace;
    discovery prunes them, so another branch's obsolete image cannot document a knob here.
    """
    image = tmp_path / "apps" / "service" / "Dockerfile"
    image.parent.mkdir(parents=True)
    image.write_text('CMD ["app", "--workers", "${CRAWLUTRON_WORKERS:-1}"]\n', encoding="utf-8")
    stale = tmp_path / ".hardstand" / "sibling" / "Dockerfile"
    stale.parent.mkdir(parents=True)
    stale.write_text('CMD ["app", "--level", "${CRAWLUTRON_RETIRED_KNOB:-info}"]\n', encoding="utf-8")
    assert stale in set(tmp_path.rglob("Dockerfile")), "the decoy must be exactly what a raw walk finds"
    admitted = _image_dockerfiles(tmp_path)
    assert admitted == (image,), f"a sibling workspace's image was admitted: {admitted}"
    knobs = _dockerfile_knobs(admitted)
    assert "CRAWLUTRON_WORKERS" in knobs
    assert "CRAWLUTRON_RETIRED_KNOB" not in knobs, "the stale image documented a retired knob"


def test_every_consumed_knob_is_documented():
    assert not _undocumented_knob_offenders(), "; ".join(_undocumented_knob_offenders())


def test_every_consumed_knob_is_documented_bites():
    """The reverse gate has to be able to fail, or it is decoration.

    Asserted against a real tree: it passes only if the walk finds a genuine
    consumer the document set omits, so deleting the walk can't turn it green.
    """
    consumed = _consumed_knobs()
    assert "CRAWLUTRON_HOST" in consumed, "the walk stopped finding real consumers"
    offenders = [
        f"{name} is read from the environment but never documented"
        for name in sorted(consumed - {"CRAWLUTRON_HOST"})
    ]
    assert len(offenders) == len(consumed) - 1
    assert _undocumented_knob_offenders() == []


def test_documented_browser_knobs_have_consumers():
    failures = _documented_knob_offenders(
        _documented_browser_knobs(),
        _production_browser_knob_references(),
    )
    assert not failures, "; ".join(failures)


def test_documented_browser_knobs_ignore_comments_and_invalid_names(
    tmp_path: pathlib.Path,
) -> None:
    """The shared parser ignores comments and invalid suffixes and keeps the exact set.

    Kills M-knob-contracts-local-parser: a local regex accepts CRAWLUTRON_BAD and
    CRAWLUTRON_SPACED from hyphenated and space-before-equals lines.
    """
    (tmp_path / ".env.example").write_text(
        "# CRAWLUTRON_COMMENTED=ignored\n"
        "CRAWLUTRON_REAL=plain\n"
        "CRAWLUTRON_=empty suffix\n"
        "CRAWLUTRON_BAD-NAME=hyphen\n"
        "CRAWLUTRON_lower=lowercase\n"
        "CRAWLUTRON_SPACED =space before equals\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text(
        "# Planted README\n\nCRAWLUTRON_DOC_ONLY is described here.\n", encoding="utf-8"
    )
    assert _documented_browser_knobs(tmp_path) == {"CRAWLUTRON_REAL", "CRAWLUTRON_DOC_ONLY"}
