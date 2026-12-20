"""Shared fixtures for the release-bite suite: disposable copies, never the live tree."""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests._release_git import git_env
from tests.chokepoint_paths import REPO_ROOT

_SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

REPO_ROOT = _SCRIPTS_DIR.parent


def run_release_cli(
    module: str, *, env: dict[str, str] | None = None, drop: tuple[str, ...] = ()
) -> subprocess.CompletedProcess[str]:
    """Run one scripts.release module from the live tree with a filtered environment."""
    environment = {key: value for key, value in os.environ.items() if key not in drop}
    environment.update(env or {})
    return subprocess.run(
        [str(REPO_ROOT / ".venv" / "bin" / "python"), "-m", module],
        capture_output=True,
        text=True,
        env=environment,
        cwd=str(REPO_ROOT),
    )


def assert_refusal(result: subprocess.CompletedProcess[str], message: str) -> None:
    combined = result.stdout + result.stderr
    assert result.returncode != 0, f"Expected refusal, got: {combined!r}"
    assert message in combined, f"Expected specific refusal, got: {combined!r}"


def git_in(root: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """Run git in the disposable repository at ``root`` with the hermetic environment."""
    git = shutil.which("git")
    assert git is not None, "git must be on PATH to build a disposable repository"
    return subprocess.run(
        [git, "-c", "user.name=bite", "-c", "user.email=bite@example.invalid", *argv],
        cwd=str(root),
        env=git_env(),
        capture_output=True,
        text=True,
        check=True,
    )


def commit_seed(root: Path, message: str) -> None:
    """Initialise ``root`` as a git repo and commit its current tree with ``message``."""
    git_in(root, "init", "-q")
    git_in(root, "add", "-A")
    git_in(root, "commit", "-q", "-m", message)


def _pin_modules() -> tuple[str, ...]:
    """Every `scripts/` module the pin tooling imports, transitively from its AST."""
    pending = ["pin_verify.py"]
    found: set[str] = set()
    while pending:
        name = pending.pop()
        if name in found:
            continue
        found.add(name)
        tree = ast.parse((_SCRIPTS_DIR / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module == "scripts":
                pending.extend(f"{alias.name}.py" for alias in node.names)
            elif node.module.startswith("scripts."):
                pending.append(node.module.removeprefix("scripts.").replace(".", "/") + ".py")
    assert len(found) > 1, "pin_verify imports no sibling scripts module"
    return tuple(sorted(found))


_PIN_MODULES = _pin_modules()


class PinTree:
    """A disposable copy of the pin-verify surface; the live tree is never written."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def add_workflow(self, name: str, body: str) -> None:
        """Add a workflow to the copy, as a commit-time author would."""
        (self.root / ".github" / "workflows" / name).write_text(body, encoding="utf-8")

    def pin(self, dependency: str) -> tuple[str, str]:
        """The (sha, version) pair the registry declares for a dependency."""
        registry = tomllib.loads((self.root / ".github" / "versions.toml").read_text(encoding="utf-8"))
        entry: dict[str, str] = registry["actions"][dependency]
        return entry["sha"], entry["version"]

    def check(self) -> subprocess.CompletedProcess[str]:
        """Run the copy's real `pin_verify.py check` from the copy root."""
        return subprocess.run(
            [sys.executable, "-m", "scripts.pin_verify", "check"],
            capture_output=True,
            text=True,
            cwd=str(self.root),
            env=git_env(),
            check=False,
        )

    def assert_single_error(self, expected: str) -> None:
        result = self.check()
        assert result.returncode == 1, result.stdout + result.stderr
        assert result.stdout.splitlines() == [expected]


@pytest.fixture
def pin_tree(tmp_path: Path) -> PinTree:
    """A disposable copy of every input `pin_verify.py check` reads."""
    root = tmp_path / "pin_tree"
    (root / "scripts").mkdir(parents=True)
    for module in _PIN_MODULES:
        shutil.copy2(REPO_ROOT / "scripts" / module, root / "scripts" / module)
    _copy_support_tree(root)
    (root / ".github").mkdir()
    shutil.copy2(REPO_ROOT / ".github" / "versions.toml", root / ".github" / "versions.toml")
    for surface in ("workflows", "actions", "action-snapshots"):
        source = REPO_ROOT / ".github" / surface
        if source.is_dir():
            shutil.copytree(source, root / ".github" / surface, ignore=shutil.ignore_patterns("__pycache__"))
    return PinTree(root)


@pytest.fixture
def scripts_tree(tmp_path: Path) -> Path:
    """A disposable copy of `scripts/`, so a bite never writes the live tree."""
    root = tmp_path / "scripts_tree"
    root.mkdir()
    shutil.copytree(_SCRIPTS_DIR, root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    _copy_support_tree(root)
    return root


def _copy_support_tree(root: Path) -> None:
    shutil.copytree(REPO_ROOT / "utils", root / "utils", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(REPO_ROOT / "pyproject.toml", root / "pyproject.toml")
