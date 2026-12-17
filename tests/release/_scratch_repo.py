"""Real scratch git repositories for release roster tests, never the live tree."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from tests._release_git import git_env

GIT = shutil.which("git") or "git"


def _environment(root: Path) -> dict[str, str]:
    """git pinned to ``root`` by path and environment, so no hook can redirect it."""
    environment = git_env()
    environment.update(
        {
            "GIT_DIR": str(root / ".git"),
            "GIT_WORK_TREE": str(root),
            "GIT_INDEX_FILE": str(root / ".git/index"),
            "GIT_AUTHOR_NAME": "Crawlutron Test Suite",
            "GIT_AUTHOR_EMAIL": "test@crawlutron.local",
            "GIT_COMMITTER_NAME": "Crawlutron Test Suite",
            "GIT_COMMITTER_EMAIL": "test@crawlutron.local",
        }
    )
    return environment


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    """Run one git command in ``root``, failing the test when git refuses."""
    return subprocess.run(
        [GIT, *arguments], cwd=root, env=_environment(root), check=True, capture_output=True
    )


def write(path: Path, text: str) -> None:
    """Write ``text`` to ``path``, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def stand_up(root: Path, member_version: str = "2.0.0") -> Path:
    """A committed two-entry workspace (root ``crawlutron`` plus member ``one``) at ``root``."""
    write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n\n'
        '[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )
    write(root / "packages/one/pyproject.toml", f'[project]\nname = "one"\nversion = "{member_version}"\n')
    for command in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "init")):
        _git(root, *command)
    return root


def commit(root: Path, message: str) -> None:
    """Commit everything currently in ``root``'s worktree."""
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)


def head_commit(root: Path) -> str:
    """The full commit id at ``root``'s HEAD."""
    return _git(root, "rev-parse", "HEAD").stdout.decode().strip()


def tags_pointing_at(root: Path, target: str) -> list[str]:
    """The tag names git itself reports at ``target``."""
    return _git(root, "tag", "--points-at", target).stdout.decode().split()


def tag(root: Path, name: str) -> None:
    """Create ``name`` at ``root``'s HEAD."""
    _git(root, "tag", name)


def annotated_tag(root: Path, name: str) -> None:
    """Create an annotated tag object named ``name`` at ``root``'s HEAD."""
    _git(root, "tag", "-a", name, "-m", name)


def pack_tag(root: Path, raw_name: bytes) -> None:
    """Record a tag at HEAD whose name may carry bytes no filename accepts."""
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    # `git update-ref` validates ref names and a loose ref must be a filename, so
    # packed-refs is the remaining door; a fresh repo has no refs to preserve.
    (root / ".git/packed-refs").write_bytes(
        b"# pack-refs with: peeled fully-peeled sorted\n" + head + b" refs/tags/" + raw_name + b"\n"
    )
