"""The coverage source helper derives its argv from pyproject and live migration dirs."""

from __future__ import annotations

import shutil
import sys
import tomllib
from pathlib import Path

from tests._coverage_contract import (
    HELPER_FLAG,
    HELPER_MODULE,
    derived_flags,
    derived_sources,
)
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT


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
    root.mkdir()
    packages = '"stale"' if stale_sources else '"alpha"'
    source = '"stale/migrations"' if stale_sources else '"packages/core/src/alpha/migrations"'
    (root / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n\n'
        "# `source_pkgs` lists 9 import names derived from the uv workspace members.\n"
        f"[tool.coverage.run]\nsource_pkgs = [\n    {packages},\n]\n"
        f"source = [\n    {source},\n]\n",
        encoding="utf-8",
    )
    shutil.copytree(REPO_ROOT / "utils", root / "utils")
    (root / "scripts").mkdir()
    for name in ("__init__.py", "coverage_source_pkgs.py", "walk_primitives.py", "git_files.py"):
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
    expected = ("--cov=alpha", "--cov=packages/core/src/alpha/migrations")
    assert tuple(proc.stdout.split()) == expected


def test_a_new_declared_migration_directory_reaches_the_helper_cli(tmp_path: Path) -> None:
    """Mutant: a hand-kept migration list misses the newly added member's directory."""
    root = _synthetic_workspace(tmp_path)
    before = run_cmd([sys.executable, "-m", HELPER_MODULE, HELPER_FLAG], cwd=root, check=True)
    assert tuple(before.stdout.split()) == (
        "--cov=alpha",
        "--cov=packages/core/src/alpha/migrations",
    )
    _member(root, "extra", "beta")
    after = run_cmd([sys.executable, "-m", HELPER_MODULE, HELPER_FLAG], cwd=root, check=True)
    assert tuple(after.stdout.split()) == (
        "--cov=alpha",
        "--cov=packages/core/src/alpha/migrations",
        "--cov=packages/extra/src/beta/migrations",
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
    """Mutant: a no-arg no-op, clobber, append-dup or prose no-op reds this structured row."""
    root = _synthetic_workspace(tmp_path, stale_sources=True)
    proc = run_cmd([sys.executable, "-m", HELPER_MODULE], cwd=root)
    assert proc.returncode == 0, proc.stderr
    text = read_file_text(root / "pyproject.toml")
    expected_document = {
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
    assert tomllib.loads(text) == expected_document
    lines = text.splitlines()
    assert "[tool.coverage.run]" in lines
    assert "# `source_pkgs` lists 1 import names derived from the uv workspace members." in lines
    assert "lists 9 import names" not in text
    assert "stale" not in text
    check = run_cmd(
        [
            sys.executable,
            "-c",
            "from pathlib import Path\n"
            "from scripts import coverage_source_pkgs as helper\n"
            "assert helper.regenerate() == Path('pyproject.toml').read_text(encoding='utf-8')\n",
        ],
        cwd=root,
    )
    assert check.returncode == 0, check.stderr
