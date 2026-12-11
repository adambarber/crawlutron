"""The commit-msg gate bites: citation AND Conventional Commit format laws (#561)."""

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

SERVICE_ROOT = REPO_ROOT
POLICY_PATH = "packages/core/src/crawlutron/models/crawl_policy.py"
# The gate resolves the author from GIT_AUTHOR_EMAIL, then `git var GIT_AUTHOR_IDENT`;
# the scratch repo must name this owner itself, never inherit the host's identity.
SCRATCH_NAME, SCRATCH_EMAIL = "Adam Owner", "owner@crawlutron.dev"
BREAKING = "feat(policy)!: drop the wire version\n\nCloses #561\n"

UNCITED = "Fix the transport bug\n"
CITED = "Fix the transport bug\n\nCloses #492\n"
CONVENTIONAL_CITED = "fix(transport): the bug\n\nCloses #492\n"
NOT_CONVENTIONAL = "update stuff\n\nCloses #492\n"
BAD_TYPE = "wibble(transport): the bug\n\nCloses #492\n"


# `git var` derives an identity from the host when none is configured; pin one so a
# machine with no gitconfig cannot decide whether the message is judgeable.
SCRATCH_IDENTITY = {
    "GIT_AUTHOR_NAME": SCRATCH_NAME,
    "GIT_AUTHOR_EMAIL": SCRATCH_EMAIL,
    "GIT_COMMITTER_NAME": SCRATCH_NAME,
    "GIT_COMMITTER_EMAIL": SCRATCH_EMAIL,
}


def _run(message: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    msg_file = tmp_path / "COMMIT_EDITMSG"
    msg_file.write_text(message, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "scripts.commit_citation_gate", str(msg_file)],
        cwd=SERVICE_ROOT,
        env=git_env(**SCRATCH_IDENTITY),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_an_uncited_message_fails_naming_the_file(tmp_path):
    completed = _run(UNCITED, tmp_path)
    assert completed.returncode != 0
    assert "COMMIT_EDITMSG" in completed.stderr
    assert "Closes #<number>" in completed.stderr


def test_a_cited_conventional_message_passes(tmp_path):
    completed = _run(CONVENTIONAL_CITED, tmp_path)
    assert completed.returncode == 0, completed.stderr


def test_a_non_conventional_subject_fails_naming_the_format_law(tmp_path):
    completed = _run(NOT_CONVENTIONAL, tmp_path)
    assert completed.returncode != 0
    assert "commit-format law" in completed.stderr.lower()
    assert "citation law" not in completed.stderr.lower()


def test_an_unknown_commit_type_fails_naming_the_format_law(tmp_path):
    completed = _run(BAD_TYPE, tmp_path)
    assert completed.returncode != 0
    assert "commit-format law" in completed.stderr.lower()


def test_an_uncited_message_names_the_citation_law_first(tmp_path):
    completed = _run(UNCITED, tmp_path)
    assert completed.returncode != 0
    assert "citation law" in completed.stderr.lower()


@pytest.fixture
def policy_repo(tmp_path: Path) -> Path:
    """A scratch repository holding the policy module at its real repo-relative path."""
    root = tmp_path / "repo"
    (root / POLICY_PATH).parent.mkdir(parents=True)
    (root / POLICY_PATH).write_text('POLICY_SCHEMA_VERSION = "2026-06-23"\n', encoding="utf-8")
    git = require_executable(GIT)
    for args in (
        ("init", "-q"),
        ("config", "user.name", SCRATCH_NAME),
        ("config", "user.email", SCRATCH_EMAIL),
        ("add", POLICY_PATH),
        ("commit", "-qm", "base"),
    ):
        completed = run_cmd([git, "-C", str(root), *args], env=git_env())
        assert completed.returncode == 0, completed.stderr
    return root


def _stage_decl(root: Path, decl: str) -> None:
    """Stage one edit of the policy module inside ``root``."""
    (root / POLICY_PATH).write_text(f"{decl}\n", encoding="utf-8")
    completed = run_cmd([require_executable(GIT), "-C", str(root), "add", POLICY_PATH], env=git_env())
    assert completed.returncode == 0, completed.stderr


def _judge(
    root: Path,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, str]:
    """Run the production gate in process, judging ``root`` as its repository."""
    msg_file = tmp_path / "COMMIT_EDITMSG"
    msg_file.write_text(message, encoding="utf-8")
    monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
    # A hook-run battery inherits the committing tree's index; the scratch repo has its own.
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    # A hook-run battery inherits the committing tree's index; the scratch repo has its own.
    monkeypatch.setattr(git_files, "REPO_ROOT", root)
    verdict = gate.main([str(msg_file)])
    return verdict, capsys.readouterr().err


def test_a_policy_change_without_a_schema_bump_is_refused_naming_the_schema_law(
    policy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A staged policy edit with no bump reaches the schema law and is refused there."""
    _stage_decl(policy_repo, "MAX_LIMITS = 3")
    verdict, err = _judge(policy_repo, BREAKING, tmp_path, monkeypatch, capsys)
    assert verdict == 1, f"the gate admitted a policy change with no schema bump: {err}"
    assert "SCHEMA LAW" in err
    assert "PROBE-AUTHOR LAW" not in err


def test_a_policy_change_with_a_schema_bump_is_admitted(
    policy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bump is what the schema law asks for, so the same shape passes with it."""
    _stage_decl(policy_repo, 'POLICY_SCHEMA_VERSION = "2026-06-24"')
    verdict, err = _judge(policy_repo, BREAKING, tmp_path, monkeypatch, capsys)
    assert verdict == 0, err


def test_a_probe_author_with_no_bump_is_refused_on_the_author_law_first(
    policy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The author law is checked before the schema law, so a probe author never reaches it."""
    _stage_decl(policy_repo, "MAX_LIMITS = 3")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "gate@example.invalid")
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(BREAKING, encoding="utf-8")
    assert gate.main([str(message)]) == 1
    err = capsys.readouterr().err
    assert "PROBE-AUTHOR LAW" in err
    assert "SCHEMA LAW" not in err


def test_a_missing_message_file_fails_loudly(tmp_path):
    completed = subprocess.run(
        [sys.executable, "-m", "scripts.commit_citation_gate", str(tmp_path / "absent")],
        cwd=SERVICE_ROOT,
        env=git_env(**SCRATCH_IDENTITY),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert completed.returncode == 2
    assert "cannot read" in completed.stderr
