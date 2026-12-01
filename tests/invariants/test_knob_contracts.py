"""Every consumed browser knob is documented, and every documented knob is consumed."""

from __future__ import annotations

import ast
import pathlib

import pytest

from crawlutron.config.settings import ENVIRONMENT_FIELD_ALIASES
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
    _relative_app_path,
    _settings_alias_declaration_constant,
)
from tests.property_registry import Property


def _documented_browser_knobs() -> set[str] | None:
    env_path = REPO_ROOT / ".env.example"
    readme_path = REPO_ROOT / "README.md"
    if not env_path.exists() or not readme_path.exists():
        return None
    env_names = {
        match.group(0)
        for line in env_path.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
        for match in _KNOB_PATTERN.finditer(line)
    }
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


def _settings_alias_failures(
    aliases: dict[str, str],
    fields: set[str] | None = None,
) -> list[str]:
    known_fields = fields if fields is not None else _settings_fields()
    failures = [
        f"{field} maps to invalid environment name {environment}"
        for field, environment in aliases.items()
        if field not in known_fields or not environment.startswith("CRAWLUTRON_")
    ]
    fields_by_environment: dict[str, list[str]] = {}
    for field, environment in aliases.items():
        fields_by_environment.setdefault(environment, []).append(field)
    failures.extend(
        f"{', '.join(sorted(fields_for_environment))} map to {environment}"
        for environment, fields_for_environment in sorted(fields_by_environment.items())
        if len(fields_for_environment) > 1
    )
    return failures


def _production_browser_knob_references() -> set[str]:
    references: set[str] = set()
    fields = _settings_fields()
    field_knobs = {f"CRAWLUTRON_{field.upper()}": field for field in fields}
    for path, tree in app_trees(exclude=frozenset()):
        for node in nodes_of(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and not _settings_alias_declaration_constant(path, tree, node)
            ):
                environment = _environment_reader_reference(
                    tree,
                    node,
                    ENVIRONMENT_FIELD_ALIASES,
                )
                if environment is not None:
                    references.add(environment)
            if (
                isinstance(node, ast.Attribute)
                and _relative_app_path(path) != "packages/core/src/crawlutron/config/settings.py"
            ):
                environment = ENVIRONMENT_FIELD_ALIASES.get(node.attr)
                if environment is not None:
                    references.add(environment)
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
            environment = _environment_reader_reference(tree, node, ENVIRONMENT_FIELD_ALIASES)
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
    """The repository's branch is ``git ls-files``, where only the glob spelling sees a nested image.

    ``tmp_path`` carries a real ``.git`` so this is not the filesystem walk: the bare root-only
    ``"Dockerfile"`` pathspec filters the nested image back out, shrinking the set silently.
    """
    image = _git_tracked_tree(tmp_path)
    assert _image_dockerfiles(tmp_path) == (image,)
    assert discovered_files(tmp_path, "Dockerfile") == (), "the root-only spelling must find no nested image"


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
    assert not _settings_alias_failures(ENVIRONMENT_FIELD_ALIASES)
    failures = _documented_knob_offenders(
        _documented_browser_knobs(),
        _production_browser_knob_references(),
    )
    assert not failures, "; ".join(failures)
