"""The coverage source helper derives its argv from pyproject and live migration dirs."""

from __future__ import annotations

import shutil
import sys
import tomllib
from pathlib import Path

import pytest

from tests._coverage_contract import (
    HELPER_FLAG,
    HELPER_MODULE,
    derived_flags,
    derived_sources,
)
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import file_bytes

_EXPECTED_DOCUMENT = {
    "tool": {
        "uv": {"workspace": {"members": ["packages/*"]}},
        "coverage": {
            "run": {
                "source_pkgs": ["alpha"],
                "source": ["packages/core/src/alpha/migrations"],
            }
        },
    }
}
_FRESH_PROSE = "# `source_pkgs` lists 1 import names derived from the uv workspace members."
_STALE_PROSE = "# `source_pkgs` lists 9 import names derived from the uv workspace members."


def _assert_regenerated_document(text: str) -> None:
    """Assert the exact regenerated TOML document and surviving header/prose."""
    assert tomllib.loads(text) == _EXPECTED_DOCUMENT
    lines = text.splitlines()
    assert lines.count("[tool.coverage.run]") == 1
    assert lines.count(_FRESH_PROSE) == 1
    assert lines.count(_STALE_PROSE) == 0
    assert "lists 9 import names" not in text
    assert "stale" not in text


def _run_helper_cli(root: Path) -> None:
    """Run the no-arg regeneration CLI in root and assert success."""
    proc = run_cmd([sys.executable, "-m", HELPER_MODULE], cwd=root)
    assert proc.returncode == 0, proc.stderr


def _member(root: Path, member: str, package: str) -> None:
    """Add one minimal uv workspace member shipping a migration directory."""
    base = root / "packages" / member
    migrations = base / "src" / package / "migrations"
    migrations.mkdir(parents=True)
    (migrations / "0001_initial.py").write_text("pass\n", encoding="utf-8")
    (base / "pyproject.toml").write_text(
        f'[project]\nname = "{package}-core"\n\n'
        f'[tool.hatch.build.targets.wheel]\npackages = ["src/{package}"]\n',
        encoding="utf-8",
    )


def _synthetic_workspace(tmp_path: Path, *, stale_sources: bool = False) -> Path:
    """A git-free uv workspace carrying the real utils and helper modules."""
    root = tmp_path / "tree"
    root.mkdir(parents=True)
    packages = '"stale"' if stale_sources else '"alpha"'
    source = '"stale/migrations"' if stale_sources else '"packages/core/src/alpha/migrations"'
    (root / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n\n'
        f"{_STALE_PROSE}\n"
        f"[tool.coverage.run]\nsource_pkgs = [\n    {packages},\n]\n"
        f"source = [\n    {source},\n]\n",
        encoding="utf-8",
    )
    shutil.copytree(REPO_ROOT / "utils", root / "utils")
    (root / "scripts").mkdir()
    for name in (
        "__init__.py",
        "coverage_source_pkgs.py",
        "toml_document.py",
        "toml_syntax.py",
        "walk_primitives.py",
        "git_files.py",
    ):
        shutil.copy2(REPO_ROOT / "scripts" / name, root / "scripts" / name)
    _member(root, "core", "alpha")
    return root


def test_the_helper_derives_pyproject_members_plus_live_migration_dirs() -> None:
    """Mutant: hardcoding the source list drops the live migration dir from the pair."""
    from scripts import coverage_source_pkgs as helper

    sources = getattr(helper, "coverage_sources", None)
    assert sources is not None, "helper must expose coverage_sources"
    assert sources() == derived_sources()
    assert tuple(f"--cov={source}" for source in sources()) == derived_flags()
    assert len(derived_flags()) == len(set(derived_flags()))


def test_the_helper_main_prints_the_cov_flags(capsys) -> None:
    """Mutant: removing the --cov-args branch makes main print nothing or return nonzero."""
    from scripts import coverage_source_pkgs as helper

    main = getattr(helper, "main", None)
    assert main is not None, "helper must expose main"
    assert main([HELPER_FLAG]) == 0
    assert tuple(capsys.readouterr().out.split()) == derived_flags()


def test_the_helper_cli_emits_the_derived_flags_from_the_module_guard(tmp_path: Path) -> None:
    """Mutant: dropping the __main__ guard or argv dispatch emits no flags."""
    root = _synthetic_workspace(tmp_path)
    proc = run_cmd([sys.executable, "-m", HELPER_MODULE, HELPER_FLAG], cwd=root, check=True)
    expected = ("--cov=alpha", "--cov=packages/core/src/alpha/migrations", "--cov=scripts", "--cov=utils")
    assert tuple(proc.stdout.split()) == expected


def test_a_new_declared_migration_directory_reaches_the_helper_cli(tmp_path: Path) -> None:
    """Mutant: a hand-kept migration list misses the newly added member's directory."""
    root = _synthetic_workspace(tmp_path)
    before = run_cmd([sys.executable, "-m", HELPER_MODULE, HELPER_FLAG], cwd=root, check=True)
    assert tuple(before.stdout.split()) == (
        "--cov=alpha",
        "--cov=packages/core/src/alpha/migrations",
        "--cov=scripts",
        "--cov=utils",
    )
    _member(root, "extra", "beta")
    after = run_cmd([sys.executable, "-m", HELPER_MODULE, HELPER_FLAG], cwd=root, check=True)
    assert tuple(after.stdout.split()) == (
        "--cov=alpha",
        "--cov=packages/core/src/alpha/migrations",
        "--cov=packages/extra/src/beta/migrations",
        "--cov=scripts",
        "--cov=utils",
    )


def test_the_helper_refuses_an_unknown_argument_with_usage(tmp_path: Path) -> None:
    """Governed CLI: an unknown argument must refuse with exit 2, never silently regenerate."""
    root = _synthetic_workspace(tmp_path)
    before = read_file_text(root / "pyproject.toml")
    proc = run_cmd([sys.executable, "-m", HELPER_MODULE, "--bogus"], cwd=root)
    assert proc.returncode == 2
    assert "usage:" in (proc.stdout + proc.stderr)
    assert read_file_text(root / "pyproject.toml") == before


def test_the_helper_no_arg_cli_rewrites_the_derived_source_lists(tmp_path: Path) -> None:
    """Mutant: no-arg no-op, clobber, append-dup, duplicate prose or return mismatch reds."""
    root = _synthetic_workspace(tmp_path / "cli", stale_sources=True)
    before = read_file_text(root / "pyproject.toml")
    _run_helper_cli(root)
    after = read_file_text(root / "pyproject.toml")
    assert after != before
    _assert_regenerated_document(after)
    return_root = _synthetic_workspace(tmp_path / "return_check", stale_sources=True)
    return_before = read_file_text(return_root / "pyproject.toml")
    returned = run_cmd(
        [
            sys.executable,
            "-c",
            "from scripts import coverage_source_pkgs as helper\nprint(helper.regenerate(), end='')\n",
        ],
        cwd=return_root,
    )
    assert returned.returncode == 0, returned.stderr
    return_after = read_file_text(return_root / "pyproject.toml")
    assert return_after != return_before
    assert returned.stdout == return_after
    _assert_regenerated_document(return_after)


PRESERVING_ORIGINAL = (
    "# keep header comment\r\n"
    '[tool.uv.workspace]\r\nmembers = ["packages/*"]\r\n\r\n'
    "# keep unrelated comment\r\n"
    "# `source_pkgs` lists all 9 import names derived from the uv workspace members.\r\n"
    "[tool.coverage.run]\r\n"
    'source_pkgs = [\r\n    "stale",\r\n]  # keep trailing array comment\r\n'
    'source = [\r\n    "stale/migrations",\r\n] # keep source trailing\r\n'
    "# keep footer comment"
)


def _assert_preserving_output(after: str) -> None:
    assert tomllib.loads(after) == _EXPECTED_DOCUMENT
    assert "\r\n" in after
    assert after.replace("\r\n", "").find("\n") == -1
    for kept in (
        "# keep header comment",
        "# keep unrelated comment",
        "# keep footer comment",
        "]  # keep trailing array comment",
        "] # keep source trailing",
        "# `source_pkgs` lists 1 import names derived from the uv workspace members.",
    ):
        assert kept in after
    assert "stale" not in after
    assert after.endswith("# keep footer comment")


def test_regenerate_preserves_comments_line_endings_and_trailing_array_comments(
    tmp_path: Path,
) -> None:
    """Kills mutant M-REGEX-SUB: a TOML rewrite must preserve non-owned bytes and comments."""
    root = _synthetic_workspace(tmp_path, stale_sources=True)
    pyproject = root / "pyproject.toml"
    pyproject.write_bytes(PRESERVING_ORIGINAL.encode("utf-8"))
    _run_helper_cli(root)
    _assert_preserving_output(file_bytes(pyproject).decode("utf-8"))


def test_regenerate_in_process_writes_the_same_preserving_bytes(tmp_path: Path) -> None:
    """Kills mutant: measuring regeneration only in a subprocess leaves its lines uncovered."""
    from scripts import coverage_source_pkgs as helper

    root = _synthetic_workspace(tmp_path, stale_sources=True)
    pyproject = root / "pyproject.toml"
    pyproject.write_bytes(PRESERVING_ORIGINAL.encode("utf-8"))
    rendered = helper.regenerate(root)
    after = file_bytes(pyproject).decode("utf-8")
    assert rendered == after
    _assert_preserving_output(after)


@pytest.mark.parametrize(
    ("old", "new", "expected_path"),
    [
        ('source_pkgs = [\n    "stale",\n]', 'source_pkgs = "broken"', "source_pkgs"),
        ('source_pkgs = [\n    "stale",\n]', "", "source_pkgs"),
        ('source = [\n    "stale/migrations",\n]', "", "source"),
    ],
    ids=["non-array", "missing-source-pkgs", "missing-source"],
)
def test_regenerate_refuses_a_missing_or_non_array_source_statement(
    tmp_path: Path, old: str, new: str, expected_path: str
) -> None:
    """Kills mutant: silently leaving a malformed coverage-run declaration unrendered."""
    root = _synthetic_workspace(tmp_path, stale_sources=True)
    pyproject = root / "pyproject.toml"
    text = read_file_text(pyproject)
    broken = text.replace(old, new)
    assert broken != text
    pyproject.write_text(broken, encoding="utf-8")
    script = (
        "from scripts import coverage_source_pkgs as helper\n"
        "try:\n    helper.regenerate()\n"
        "except ValueError as error:\n    print(error)\n"
        "else:\n    raise SystemExit(1)\n"
    )
    proc = run_cmd([sys.executable, "-c", script], cwd=root)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        f"pyproject.toml: expected one ('tool', 'coverage', 'run', '{expected_path}') array statement"
    )


def test_regenerate_in_process_refuses_a_missing_source_statement(tmp_path: Path) -> None:
    """Kills mutant: missing declaration is silently left unwritten in process."""
    from scripts import coverage_source_pkgs as helper

    root = _synthetic_workspace(tmp_path, stale_sources=True)
    pyproject = root / "pyproject.toml"
    text = read_file_text(pyproject).replace('source = [\n    "stale/migrations",\n]', "")
    pyproject.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as raised:
        helper.regenerate(root)
    assert str(raised.value) == (
        "pyproject.toml: expected one ('tool', 'coverage', 'run', 'source') array statement"
    )
