"""The commit-msg gate bites: citation AND Conventional Commit format laws (#561)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from scripts.executables import require_executable
from tests._release_git import git_env
from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT

UNCITED = "Fix the transport bug\n"
CITED = "Fix the transport bug\n\nCloses #492\n"
CONVENTIONAL_CITED = "fix(transport): the bug\n\nCloses #492\n"
NOT_CONVENTIONAL = "update stuff\n\nCloses #492\n"
BAD_TYPE = "wibble(transport): the bug\n\nCloses #492\n"


def _run_process(
    argv: list[str], *, cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one command capturing both streams, so a refusal stays readable."""
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False, timeout=30)


def _run(message: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the gate over ``tmp_path`` from the service root, on the service tree."""
    return _gate(SERVICE_ROOT, message, tmp_path)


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


def test_a_missing_message_file_fails_loudly(tmp_path):
    completed = _run_process(
        [sys.executable, "-m", "scripts.commit_citation_gate", str(tmp_path / "absent")],
        cwd=SERVICE_ROOT,
    )
    assert completed.returncode == 2
    assert "cannot read" in completed.stderr


POLICY = Path("packages/core/src/crawlutron/models/crawl_policy.py")
BUMPED_POLICY = 'POLICY_SCHEMA_VERSION = "2"\n'
UNVERSIONED_POLICY = "POLICY_LIMITS = ()\n"
BREAKING_CITED = "feat(policy)!: reshape the policy model\n\nCloses #1857\n"
PLAIN_CITED = "fix(policy): a message\n\nCloses #1857\n"


def _scratch_git(root: Path, *argv: str) -> None:
    """One git command in a scratch repo, hermetic and loud on failure."""
    completed = _run_process(
        [
            require_executable("git"),
            "-c",
            "user.name=gate",
            "-c",
            "user.email=gate@example.invalid",
            *argv,
        ],
        cwd=root,
        env=git_env(),
    )
    assert completed.returncode == 0, completed.stderr


def _policy_repo(root: Path, text: str, *, seeded: bool) -> Path:
    """A scratch repo holding a policy file, its HEAD born only when asked."""
    (root / POLICY).parent.mkdir(parents=True)
    (root / POLICY).write_text(text, encoding="utf-8")
    _scratch_git(root, "init", "-q", ".")
    _scratch_git(root, "add", "-A")
    if seeded:
        _scratch_git(root, "commit", "-qm", "chore: seed the tree (#1)")
    return root


def _gate(
    cwd: Path, message: str, workdir: Path, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the gate against ``cwd`` with a hermetic environment plus ``extra_env``."""
    msg_file = workdir / "COMMIT_EDITMSG"
    msg_file.write_text(message, encoding="utf-8")
    environ = dict(git_env(), PYTHONPATH=str(SERVICE_ROOT))
    environ.update(extra_env or {})
    return _run_process(
        [sys.executable, "-m", "scripts.commit_citation_gate", str(msg_file)],
        cwd=cwd,
        env=environ,
    )


def test_a_first_commit_that_left_the_policy_unversioned_refuses(tmp_path):
    """An unborn HEAD used to make the law skip the policy file entirely (#1857)."""
    repo = _policy_repo(tmp_path / "repo", UNVERSIONED_POLICY, seeded=False)
    completed = _gate(repo, BREAKING_CITED, tmp_path)
    assert completed.returncode != 0, completed.stderr
    assert "SCHEMA LAW" in completed.stderr


def test_a_first_commit_that_versions_the_policy_is_quiet(tmp_path):
    """An unborn HEAD is not a git failure: the staged tree is readable and clean."""
    repo = _policy_repo(tmp_path / "repo", BUMPED_POLICY, seeded=False)
    completed = _gate(repo, BREAKING_CITED, tmp_path)
    assert completed.returncode == 0, completed.stderr


def test_the_schema_law_answers_about_this_tree_despite_an_inherited_git_dir(tmp_path):
    """A borrowed GIT_DIR must not describe another repo, whether it says red or green."""
    host = _policy_repo(tmp_path / "host", BUMPED_POLICY, seeded=True)
    borrowed = _policy_repo(tmp_path / "borrowed", BUMPED_POLICY, seeded=True)
    (host / POLICY).write_text(UNVERSIONED_POLICY, encoding="utf-8")
    _scratch_git(host, "add", "-A")
    poisoned = {"GIT_DIR": str(borrowed / ".git")}
    borrowed_says_clean = _gate(host, BREAKING_CITED, tmp_path, poisoned)
    assert borrowed_says_clean.returncode != 0, borrowed_says_clean.stderr
    assert "SCHEMA LAW" in borrowed_says_clean.stderr
    assert _gate(host, BREAKING_CITED, tmp_path).returncode != 0


def test_git_absent_from_path_refuses_with_a_named_law(tmp_path):
    """Empty and unreadable must never be the same answer: git missing refuses (#1857)."""
    repo = _policy_repo(tmp_path / "repo", BUMPED_POLICY, seeded=True)
    blind = tmp_path / "empty-bin"
    blind.mkdir()
    completed = _gate(repo, PLAIN_CITED, tmp_path, {"PATH": str(blind)})
    assert completed.returncode != 0, completed.stderr
    assert "VERIFY LAW" in completed.stderr


def test_the_shared_git_env_strips_ambient_git_state(monkeypatch):
    """git_env() is the gate's hermeticity: no GIT_*, both config layers neutralized."""
    monkeypatch.setenv("GIT_DIR", str(Path("elsewhere")))
    monkeypatch.setenv("GIT_INDEX_FILE", str(Path("elsewhere") / "index"))
    environment = git_env()
    declared = {key for key in environment if key.startswith("GIT_")}
    assert declared == {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"}
    assert "GIT_DIR" not in environment
    assert environment["GIT_CONFIG_GLOBAL"] == os.devnull
    assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
