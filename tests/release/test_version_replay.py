"""The release replay gate (#2298): a verdict about the served version reds it before a release ships.

Nothing here types the live version. A version-shaped literal would select this module into the
replay it defines, so every literal below is derived from ``SHIPPED`` by arithmetic instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from scripts.release import version_replay
from scripts.walk_primitives import read_file_text
from tests._ci_contract import RELEASE_WORKFLOW_PATH, SERVICE_ROOT
from utils.git import run_git

#: The version this tree ships, spelled by arithmetic: a literal here would taint this module.
SHIPPED = ".".join(str(part) for part in (0, 7, 0))
NEXT_MINOR = version_replay.bumped(SHIPPED, "next-minor")
NEXT_MAJOR = version_replay.bumped(SHIPPED, "next-major")

REPORT_PLUGIN = read_file_text(SERVICE_ROOT / "scripts" / "release" / "_replay_report.py")

#: The repair (#2298): the skew is derived from the served version, exactly as the fix derives it.
_DERIVED = '''"""The repair (#2298): the skew is derived from the served version."""
from tests.cli._contract_fixture import VERSION, skewed_version


def test_identity_skew_between_discovery_documents_refuses() -> None:
    """Green at every version: the skew steps away from whatever is served."""
    assert skewed_version() != VERSION
'''

#: The #2297 shape: a verdict about the served version written against a literal.
_LEAKY = '''"""The #2297 shape: verdicts about the served version written against literals."""
from tests.cli._contract_fixture import VERSION, skewed_version


def test_a_skew_is_any_version_the_literal_is_not() -> None:
    """Green at every release except the one naming the literal: the #2297 incident."""
    assert "0.8.0" != VERSION


def test_the_skew_helper_still_steps_away() -> None:
    """Fixture-derived, so quiet at both replays whatever the literal says."""
    assert skewed_version() != VERSION
'''

#: The shipped-version equality: green on one release only, which is why the horizon is short.
_EQUALITY = '''"""A verdict that the served version is one exact release."""
from tests.cli._contract_fixture import VERSION


def test_the_served_version_is_the_released_one() -> None:
    """Green only at the release the literal names (#2298)."""
    assert VERSION == "{literal}"
'''

#: Fixture literals: paths and planted trees, never the served version (#2298's quiet half).
_QUIET = '''"""Fixture literals: the quiet half of the matrix (#2298)."""
from pathlib import Path

from tests.cli._pins import PLANTED


def test_a_planted_literal_is_fixture_input(tmp_path: Path) -> None:
    """The literal is written into a temporary tree, never compared with what is served."""
    planted = tmp_path / "pyproject.toml"
    planted.write_text(f'[project]\\nversion = "{PLANTED}"\\n', encoding="utf-8")
    assert PLANTED in planted.read_text(encoding="utf-8")
'''

#: A literal-holding fixture: its importer is selected through the import edge, not a name list.
_PINS = '''"""Fixture literals the matrix says must stay quiet (#2298)."""
PLANTED = "9.9.9"
'''

#: A module the sweep must leave alone: no literal, and nothing imports a literal from it.
_UNRELATED = '''"""A module with no version literal: the sweep must not select it."""
from pathlib import PurePosixPath


def test_something_unrelated_to_versions() -> None:
    """A real assertion that names no version, so the AST leaves this module out."""
    assert PurePosixPath("a/b").name == "b"
'''

#: A copy that will not collect: the crash the matrix keeps apart from a verdict.
_BROKEN = '''"""A copy that will not collect."""
import this_module_does_not_exist

MISSING = "4.5.6"
'''

#: The served version, read from the tree exactly as the real contract fixture reads it.
_FIXTURE = '''"""The served version, read from the tree the way the contract fixture reads it."""
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SERVED = tomllib.loads((ROOT / "packages/core/pyproject.toml").read_text(encoding="utf-8"))
VERSION = _SERVED["project"]["version"]


def skewed_version() -> str:
    """A version that is never the served one, derived rather than typed."""
    return f"{int(VERSION.partition('.')[0]) + 1}.0.0"
'''


def _write(path: Path, text: str) -> None:
    """Write one file in a synthetic tree, creating its parents."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def synthetic_tree(base: Path, *, comparison: str | None = None, broken: bool = False) -> Path:
    """A workspace at ``SHIPPED`` whose tests carry both halves of the failure matrix."""
    _write(
        base / "pyproject.toml",
        f'[project]\nname = "sample-workspace"\nversion = "{SHIPPED}"\n'
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n',
    )
    _write(base / ".release-please-manifest.json", json.dumps({".": SHIPPED, "packages/core": SHIPPED}))
    _write(
        base / "packages/core/pyproject.toml",
        f'[project]\nname = "sample-core"\nversion = "{SHIPPED}"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/sample"]\n',
    )
    _write(base / "packages/core/src/sample/__init__.py", "")
    markers = (
        "scripts/__init__.py",
        "scripts/release/__init__.py",
        "tests/__init__.py",
        "tests/cli/__init__.py",
    )
    for marker in markers:
        _write(base / marker, "")
    _write(base / "scripts/release/_replay_report.py", REPORT_PLUGIN)
    _write(base / "tests/cli/_contract_fixture.py", _FIXTURE)
    _write(base / "tests/cli/_pins.py", _PINS)
    _write(base / "tests/cli/test_contract.py", _LEAKY if comparison is None else comparison)
    _write(base / "tests/test_quiet.py", _QUIET)
    _write(base / "tests/test_unrelated.py", _UNRELATED)
    if broken:
        _write(base / "tests/test_broken.py", _BROKEN)
    version_replay.committed(base)
    return base


def _needs(job: dict[str, object]) -> set[str]:
    """A job's ``needs`` as a set, whichever spelling the workflow uses."""
    needs = job.get("needs", ())
    if isinstance(needs, str):
        return {needs}
    if isinstance(needs, list):
        return {str(item) for item in needs}
    return set()


def _selected(tree: Path) -> set[str]:
    """The AST selection as repo-relative paths, which is what the gate prints a count of."""
    return {path.relative_to(tree).as_posix() for path in version_replay.selected_files(tree)}


def test_the_ast_selects_the_literal_holders_and_their_importers(tmp_path: Path) -> None:
    """A literal selects its own file; a literal-only fixture selects the test importing it."""
    tree = synthetic_tree(tmp_path / "tree")
    assert _selected(tree) == {"tests/cli/test_contract.py", "tests/test_quiet.py"}


def test_the_matrix_red_names_the_row_that_depends_on_the_served_version(tmp_path: Path, capsys) -> None:
    """MUST RED: a skew literal passes at ``SHIPPED`` and fails at the release naming it."""
    tree = synthetic_tree(tmp_path / "tree")
    code = version_replay.main(["--root", str(tree)])
    out = capsys.readouterr().out
    row = "tests/cli/test_contract.py::test_a_skew_is_any_version_the_literal_is_not"
    assert code == version_replay.EXIT_DEFECT, out
    assert f"version replay: {row} fails at {NEXT_MINOR} but passes at {SHIPPED}" in out, out
    assert f"selected={len(_selected(tree))} files" in out, out


def test_the_matrix_red_catches_a_row_that_agrees_with_only_one_release(tmp_path: Path, capsys) -> None:
    """MUST RED: an equality row reds at both horizons, so a distant release cannot hide it."""
    tree = synthetic_tree(tmp_path / "tree", comparison=_EQUALITY.replace("{literal}", SHIPPED))
    assert version_replay.main(["--root", str(tree)]) == version_replay.EXIT_DEFECT
    out = capsys.readouterr().out
    row = "tests/cli/test_contract.py::test_the_served_version_is_the_released_one"
    assert f"version replay: {row} fails at {NEXT_MINOR} but passes at {SHIPPED}" in out, out
    assert f"version replay: {row} fails at {NEXT_MAJOR} but passes at {SHIPPED}" in out, out


def test_the_matrix_stays_quiet_on_a_fixture_literal_and_a_derived_skew(tmp_path: Path, capsys) -> None:
    """MUST STAY QUIET: the planted ``tmp_path`` literal and the derived skew, at every version."""
    tree = synthetic_tree(tmp_path / "tree", comparison=_DERIVED)
    assert version_replay.main(["--root", str(tree)]) == version_replay.EXIT_OK
    out = capsys.readouterr().out
    assert "fails at" not in out, out
    assert f"version replay: quiet at {NEXT_MINOR}, {NEXT_MAJOR}" in out, out
    assert f"version replay: baseline at {SHIPPED} green across " in out, out


def test_one_step_judges_only_its_own_release(tmp_path: Path, capsys) -> None:
    """``--steps`` bounds the run to one horizon, which is what a caller with a tight budget uses."""
    tree = synthetic_tree(tmp_path / "tree", comparison=_DERIVED)
    assert version_replay.main(["--root", str(tree), "--steps", "next-major"]) == version_replay.EXIT_OK
    out = capsys.readouterr().out
    assert f"version replay: quiet at {NEXT_MAJOR}" in out, out
    assert NEXT_MINOR not in out, out


def test_a_copy_that_will_not_build_is_a_crash_and_never_a_verdict(tmp_path: Path, capsys) -> None:
    """MUST DISTINGUISH: an unbuildable copy exits 2 and prints no version-dependence line."""
    tree = synthetic_tree(tmp_path / "tree", broken=True)
    code = version_replay.main(["--root", str(tree)])
    out = capsys.readouterr().out
    assert code == version_replay.EXIT_CRASH, out
    assert f"version replay: the scratch copy could not be built at {SHIPPED}: pytest exited 2" in out, out
    assert "fails at" not in out, out


def test_the_replay_never_mutates_the_tree_it_checks(tmp_path: Path) -> None:
    """The tree's own status is empty before and after: every replay happens in a copy."""
    tree = synthetic_tree(tmp_path / "tree")
    assert run_git("status", "--porcelain", root=tree) == b""
    assert version_replay.main(["--root", str(tree)]) == version_replay.EXIT_DEFECT
    assert version_replay.uncommitted(tree) == ""
    assert read_file_text(tree / "pyproject.toml").count(f'version = "{SHIPPED}"') == 1


def test_the_release_workflow_replays_versions_before_it_publishes() -> None:
    """The release job runs ahead of ``publish``, and a manual dispatch can still reach it."""
    workflow = yaml.safe_load(read_file_text(RELEASE_WORKFLOW_PATH))
    jobs = workflow["jobs"]
    assert "version-replay" in jobs, sorted(jobs)
    assert "version-replay" in _needs(jobs["publish"]), jobs["publish"].get("needs")
    replay = jobs["version-replay"]
    assert any("scripts.release.version_replay" in str(step.get("run", "")) for step in replay["steps"])
    assert replay["permissions"] == {"contents": "read"}, replay["permissions"]
    triggers = workflow.get("on", workflow.get(True))
    assert "workflow_dispatch" in triggers, triggers
