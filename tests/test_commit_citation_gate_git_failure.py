"""The schema law must fail closed: a git query that never answered is not "nothing changed".

Mutant killed: any gate that reads a failed git call as an empty path list. The first four
rows red that mutant; the last four prove the quiet verdicts still needed a real answer.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import scripts.git_files as git_files
from scripts import commit_citation_gate as gate
from scripts.commit_citation_gate import main

Capture = pytest.CaptureFixture[str]
POLICY = "packages/core/src/crawlutron/models/crawl_policy.py"
_SCHEMA_REFUSAL = "SCHEMA LAW"
_UNANSWERED = "did not answer"
_BREAKING = "feat(policy)!: drop the wire version\n\nCloses #1858\n"
_PLAIN = "chore(policy): tidy a comment\n\nCloses #1858\n"
_IDENTITY = ("-c", "user.name=Gate Probe", "-c", "user.email=probe@example.test")
_BASE_POLICY = 'POLICY_SCHEMA_VERSION = "9"\nother = 1\n'


def _git(root: Path, *args: str, keep_index: bool = False) -> str:
    """One setup command; a setup failure must be loud, never a silent skip."""
    output = git_files.run_git(*args, root=root, keep_index=keep_index)
    assert output is not None, f"setup failed: git {' '.join(args)}"
    return output.decode()


def _stage_policy(root: Path, body: str, *, keep_index: bool = False) -> Path:
    """Write the policy file with ``body`` and stage everything under ``root``."""
    target = root / POLICY
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    _git(root, "add", "-A", keep_index=keep_index)
    return target


def _commit(root: Path, body: str) -> None:
    """Stage ``body`` as the policy file and record it as this repo's base commit."""
    _stage_policy(root, body)
    _git(root, *_IDENTITY, "commit", "-q", "--no-verify", "-m", "base")


def _message(tmp_path: Path, text: str) -> str:
    """Write the commit message the gate reads and return its path."""
    path = tmp_path / "COMMIT_EDITMSG"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _rewrite_policy(root: Path, body: str, *, keep_index: bool = False) -> None:
    """Commit the base schema version, then stage ``body`` as the change the gate judges."""
    _commit(root, _BASE_POLICY)
    _stage_policy(root, body, keep_index=keep_index)


def _assert_schema_refusal(tmp_path: Path, capsys: Capture) -> None:
    """The breaking message against the policy change must red with the schema law."""
    assert main([_message(tmp_path, _BREAKING)]) == 1
    assert _SCHEMA_REFUSAL in capsys.readouterr().err


def _assert_quiet(tmp_path: Path, capsys: Capture, message: str) -> None:
    """A permitted change must exit 0 and leave stderr empty."""
    assert main([_message(tmp_path, message)]) == 0
    assert capsys.readouterr().err == ""


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch repository wired in as the tree the gate answers about, free of hook state."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.setattr(git_files, "REPO_ROOT", root)
    return root


def test_an_unborn_head_without_a_schema_version_is_refused(
    repo: Path, tmp_path: Path, capsys: Capture
) -> None:
    _stage_policy(repo, "other = 1\n")
    _assert_schema_refusal(tmp_path, capsys)


def test_a_deleted_schema_version_is_refused(repo: Path, tmp_path: Path, capsys: Capture) -> None:
    _rewrite_policy(repo, "other = 1\n")
    _assert_schema_refusal(tmp_path, capsys)


def test_a_borrowed_git_dir_does_not_answer_for_another_repo(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capture
) -> None:
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    _git(decoy, "init", "-q")
    _commit(decoy, "unrelated = 1\n")
    _rewrite_policy(repo, "other = 1\n")
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    _assert_schema_refusal(tmp_path, capsys)


def test_a_temporary_index_commit_is_judged_from_that_index(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capture
) -> None:
    _rewrite_policy(repo, "other = 1\n", keep_index=True)
    clean = tmp_path / "clean-index"
    shutil.copyfile(repo / ".git" / "index", clean)
    alternate = tmp_path / "alternative-index"
    shutil.copyfile(repo / ".git" / "index", alternate)
    monkeypatch.setenv("GIT_INDEX_FILE", str(alternate))
    # The worktree index must stay clean whatever the gate honoured, so only the
    # alternate index carries the deletion the gate has to judge.
    shutil.copyfile(clean, repo / ".git" / "index")
    _assert_schema_refusal(tmp_path, capsys)


def test_a_missing_ambient_index_does_not_replace_the_real_one(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capture
) -> None:
    _rewrite_policy(repo, 'POLICY_SCHEMA_VERSION = "10"\nother = 1\n')
    # A stash helper can hand a path that is not an index; honoring it would judge an
    # empty tree (the policy gone, no bump) instead of the bump git is committing.
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo / ".git" / "absent-index"))
    _assert_quiet(tmp_path, capsys, _BREAKING)


def _judge_missing_answer(tmp_path: Path, capsys: Capture) -> str:
    """Run the gate on the breaking message and assert the unanswered refusal envelope."""
    assert main([_message(tmp_path, _BREAKING)]) == 1
    err = capsys.readouterr().err
    assert _UNANSWERED in err
    assert _SCHEMA_REFUSAL not in err
    return err


def test_a_failed_policy_patch_read_is_refused_as_unanswered(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capture
) -> None:
    _rewrite_policy(repo, "other = 1\n")
    real = gate.run_git

    def _patch_read_fails(*args: str, keep_index: bool = False) -> bytes | None:
        return None if args[:2] == ("diff", "--cached") else real(*args, keep_index=keep_index)

    monkeypatch.setattr(gate, "run_git", _patch_read_fails)
    _judge_missing_answer(tmp_path, capsys)


def test_a_missing_git_refuses_naming_the_command(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capture
) -> None:
    _rewrite_policy(repo, "other = 1\n")
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    err = _judge_missing_answer(tmp_path, capsys)
    assert "git diff" in err


def test_a_non_breaking_commit_is_quiet(repo: Path, tmp_path: Path, capsys: Capture) -> None:
    _rewrite_policy(repo, "other = 2\n")
    _assert_quiet(tmp_path, capsys, _PLAIN)


def test_a_bumped_schema_is_quiet(repo: Path, tmp_path: Path, capsys: Capture) -> None:
    _rewrite_policy(repo, 'POLICY_SCHEMA_VERSION = "10"\nother = 1\n')
    _assert_quiet(tmp_path, capsys, _BREAKING)


def test_an_untouched_schema_value_is_refused(repo: Path, tmp_path: Path, capsys: Capture) -> None:
    _rewrite_policy(repo, 'POLICY_SCHEMA_VERSION = "9"\nother = 2\n')
    _assert_schema_refusal(tmp_path, capsys)
