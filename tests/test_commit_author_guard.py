"""The commit-msg hook refuses unauthorized authorship: no co-author trailer, no probe author.

Mutants killed: a trailer pattern that matches any line (prose reds), one that matches
nothing (trailers pass), and an author law that never reads the identity.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import scripts.commit_citation_gate as gate
import scripts.git_files as git_files
from scripts.executables import GIT, require_executable
from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT

OWNER_NAME, OWNER_EMAIL = "Adam Owner", "owner@crawlutron.dev"
PROBE_NAME, PROBE_EMAIL = "Gate Probe", "gate@example.invalid"
CITED = "test(guard): a cited subject\n\nCloses #2164\n"


def _git(root: Path, *args: str) -> None:
    """One setup command; a setup failure must be loud, never a silent skip."""
    completed = run_cmd([require_executable(GIT), "-C", str(root), *args], env=git_env())
    assert completed.returncode == 0, completed.stderr


def _repository(tmp_path: Path, email: str, name: str = OWNER_NAME) -> Path:
    """A scratch repository whose local config carries ``name``/``email``."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.name", name)
    _git(root, "config", "user.email", email)
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A scratch repository whose real commit-msg hook runs the production gate."""
    root = _repository(tmp_path, OWNER_EMAIL)
    hook = root / ".git" / "hooks" / "commit-msg"
    hook.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -m scripts.commit_citation_gate "$1"\n',
        encoding="utf-8",
    )
    hook.chmod(0o755)
    return root


def _commit(
    root: Path, *, name: str = OWNER_NAME, email: str = OWNER_EMAIL, trailer: str = ""
) -> subprocess.CompletedProcess[str]:
    """Attempt one commit through the installed hook as ``name``/``email``."""
    env = git_env(
        GIT_AUTHOR_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=name,
        GIT_COMMITTER_EMAIL=email,
        PYTHONPATH=str(REPO_ROOT),
    )
    return run_cmd(
        [require_executable(GIT), "-C", str(root), "commit", "-q", "--allow-empty", "-m", CITED + trailer],
        env=env,
        cwd=root,
    )


def test_a_co_author_trailer_is_refused_naming_the_trailer_law(repo: Path) -> None:
    completed = _commit(repo, trailer="\nCo-authored-by: Gate Probe <gate@example.invalid>\n")
    assert completed.returncode != 0, "the hook admitted a co-author trailer"
    assert "CO-AUTHOR TRAILER LAW" in completed.stderr
    assert "PROBE-AUTHOR LAW" not in completed.stderr


def test_a_probe_author_is_refused_naming_the_probe_author_law(repo: Path) -> None:
    completed = _commit(repo, name=PROBE_NAME, email=PROBE_EMAIL)
    assert completed.returncode != 0, "the hook admitted a probe-authored commit"
    assert "PROBE-AUTHOR LAW" in completed.stderr
    assert "CO-AUTHOR TRAILER LAW" not in completed.stderr


def test_an_owner_authored_cited_commit_is_admitted(repo: Path) -> None:
    completed = _commit(repo)
    assert completed.returncode == 0, completed.stderr


def test_a_prose_mention_of_a_co_author_is_not_a_trailer(repo: Path) -> None:
    prose = "\nThe co-author trailer (Co-authored-by:) is refused at line start.\n"
    completed = _commit(repo, trailer=prose)
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    ("email", "expected"),
    [
        ("gate@example.invalid", 1),
        ("probe@example.test", 1),
        ("probe@sub.example.invalid", 1),
        ("gate@notexample.invalid", 0),
        ("owner@crawlutron.dev", 0),
    ],
    ids=["probe", "probe-test-domain", "probe-subdomain", "lookalike-domain", "owner"],
)
def test_the_author_law_matches_the_probe_domains_exactly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    email: str,
    expected: int,
) -> None:
    root = _repository(tmp_path, email)
    monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
    monkeypatch.setattr(git_files, "REPO_ROOT", root)
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(CITED, encoding="utf-8")
    assert gate.main([str(message)]) == expected
    err = capsys.readouterr().err
    if expected:
        assert "PROBE-AUTHOR LAW" in err
    else:
        assert err == ""


@pytest.mark.parametrize("answer", [None, b"not an identity"], ids=["no-answer", "malformed"])
def test_an_unreadable_identity_is_refused_not_assumed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: bytes | None,
) -> None:
    monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
    monkeypatch.setattr(gate, "run_git", lambda *args, **kwargs: answer)
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(CITED, encoding="utf-8")
    assert gate.main([str(message)]) == 1
    err = capsys.readouterr().err
    assert "cannot be judged" in err
    assert "PROBE-AUTHOR LAW" not in err
