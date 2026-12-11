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
SUBJECT = "test(guard): a cited subject"
CITED = f"{SUBJECT}\n\nCloses #1898\n"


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
    root: Path,
    *,
    name: str = OWNER_NAME,
    email: str = OWNER_EMAIL,
    trailer: str = "",
    subject: str = SUBJECT,
) -> subprocess.CompletedProcess[str]:
    """Attempt one commit through the installed hook as ``name``/``email``."""
    env = git_env(
        GIT_AUTHOR_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=name,
        GIT_COMMITTER_EMAIL=email,
        PYTHONPATH=str(REPO_ROOT),
    )
    message = f"{subject}\n\nCloses #1898\n{trailer}"
    return run_cmd(
        [require_executable(GIT), "-C", str(root), "commit", "-q", "--allow-empty", "-m", message],
        env=env,
        cwd=root,
    )


@pytest.mark.parametrize(
    "trailer",
    [
        "\nCo-authored-by: Gate Probe <gate@example.invalid>\n",
        "\nCo-Authored-By: Gate Probe <gate@example.invalid>\n",
        "\nco-authored-by: Gate Probe <gate@example.invalid>\n",
        "\nCo-authored-by : Gate Probe <gate@example.invalid>\n",
    ],
    ids=["canonical", "mixed-case", "lowercase", "spaced-colon"],
)
def test_a_co_author_trailer_is_refused_naming_the_trailer_law(repo: Path, trailer: str) -> None:
    completed = _commit(repo, trailer=trailer)
    assert completed.returncode != 0, f"the hook admitted a co-author trailer: {trailer!r}"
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


@pytest.mark.parametrize(
    "subject",
    ["feat(policy)!: drop the wire version", "fix(policy): repair the wire version"],
    ids=["breaking-feat", "plain-fix"],
)
def test_a_probe_author_is_refused_whatever_the_subject_type(repo: Path, subject: str) -> None:
    """The author law runs on every message: a breaking feat must not skip it."""
    completed = _commit(repo, name=PROBE_NAME, email=PROBE_EMAIL, subject=subject)
    assert completed.returncode != 0, f"the hook admitted a probe-authored {subject!r}"
    assert "PROBE-AUTHOR LAW" in completed.stderr
    assert "SCHEMA LAW" not in completed.stderr


@pytest.mark.parametrize(
    ("body", "expected", "marker"),
    [
        ('POLICY_SCHEMA_VERSION = "9"\nother = 2\n', 1, "SCHEMA LAW"),
        ('POLICY_SCHEMA_VERSION = "10"\nother = 2\n', 0, ""),
    ],
    ids=["unbumped-refused", "bumped-admitted"],
)
def test_an_owner_authored_breaking_feat_still_reaches_the_schema_law(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    body: str,
    expected: int,
    marker: str,
) -> None:
    """Ordering the author law first must not disable the schema law for the owner.

    In-process against a scratch repo, so the verdict never needs this checkout's ``.git``.
    """
    root = _repository(tmp_path, OWNER_EMAIL)
    policy = root / gate._POLICY_PATH
    policy.parent.mkdir(parents=True)
    policy.write_text('POLICY_SCHEMA_VERSION = "9"\nother = 1\n', encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    policy.write_text(body, encoding="utf-8")
    _git(root, "add", "-A")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", OWNER_EMAIL)
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    monkeypatch.setattr(git_files, "REPO_ROOT", root)
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("feat(policy)!: drop the wire version\n\nCloses #1898\n", encoding="utf-8")
    assert gate.main([str(message)]) == expected
    err = capsys.readouterr().err
    if marker:
        assert marker in err
    else:
        assert err == ""


@pytest.mark.parametrize(
    "prose",
    [
        "\nThe co-author trailer (Co-authored-by:) is refused at line start.\n",
        "\nCo-authored-by: is the trailer this repository refuses, quoted inside a sentence.\n"
        "That paragraph is prose: git parses no trailer from it.\n",
        "\nThis paragraph is prose and the next line is not a trailer block.\n"
        "Co-authored-by: Gate Probe <gate@example.invalid>\n",
    ],
    ids=["quoted-in-sentence", "line-initial-key-then-prose", "glued-to-prose-line"],
)
def test_a_prose_mention_of_a_co_author_is_not_a_trailer(repo: Path, prose: str) -> None:
    """Git parses trailers from trailer blocks only, so a prose mention is admitted."""
    completed = _commit(repo, trailer=prose)
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    "trailer",
    [
        "\n---\npatch shape\n\nCo-authored-by: Gate Probe <gate@example.invalid>\n",
        "\nCo-authored-by: Gate Probe <gate@example.invalid>\n\n---\npatch text\n",
    ],
    ids=["after-a-divider", "before-a-divider"],
)
def test_a_co_author_trailer_across_a_patch_divider_is_refused(repo: Path, trailer: str) -> None:
    """A ``---`` divider hides the trailer from one parse or the other, never from both."""
    completed = _commit(repo, trailer=trailer)
    assert completed.returncode != 0, f"the hook admitted a trailer across a divider: {trailer!r}"
    assert "CO-AUTHOR TRAILER LAW" in completed.stderr


def test_a_trailer_glued_to_a_divider_line_is_not_a_trailer(repo: Path) -> None:
    """``---`` glued to the key makes one paragraph that git parses as no trailer.

    The law follows git's parser, so this shape is quiet under both parses; it is
    pinned so a future widening cannot red prose that git never read as a trailer.
    """
    completed = _commit(repo, trailer="\n---\nCo-authored-by: Gate Probe <gate@example.invalid>\n")
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    "trailer",
    [
        "\nCo-authored-by:\tGate Probe <gate@example.invalid>\n",
        "\nCo-Authored-By :\tGate Probe <gate@example.invalid>\n",
        "\nco-authored-by:\n  folded continuation <gate@example.invalid>\n",
    ],
    ids=["tab-separated", "spaced-colon-tab", "folded-continuation"],
)
def test_a_co_author_trailer_git_still_parses_is_refused(repo: Path, trailer: str) -> None:
    """Git's parser ignores case, colon spacing and folding, so the gate follows it."""
    completed = _commit(repo, trailer=trailer)
    assert completed.returncode != 0, f"the hook admitted a parsed trailer: {trailer!r}"
    assert "CO-AUTHOR TRAILER LAW" in completed.stderr


def test_a_newline_before_the_colon_is_not_a_trailer(repo: Path) -> None:
    """A key and its colon split across lines parse as no trailer, so it stays quiet.

    The pre-filter must not match either: ``\\s*`` would read the newline as the
    separator and red this prose shape without git ever parsing a trailer.
    """
    completed = _commit(repo, trailer="\nCo-authored-by\n: Gate Probe <gate@example.invalid>\n")
    assert completed.returncode == 0, completed.stderr


def test_the_candidate_pre_filter_never_spans_a_newline() -> None:
    """The pre-filter is a line-local match; a newline before the colon is not its shape."""
    assert gate._CO_AUTHOR_CANDIDATE.search("Co-authored-by\n: x\n") is None
    assert gate._CO_AUTHOR_CANDIDATE.search("Co-authored-by:\tx\n") is not None


def test_an_unparseable_message_is_refused_not_assumed_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A git that cannot parse trailers leaves the law unknown, which is a refusal."""
    monkeypatch.setattr(gate, "run_git", lambda *args, **kwargs: None)
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(CITED + "\nCo-authored-by: Gate Probe <gate@example.invalid>\n", encoding="utf-8")
    assert gate.main([str(message)]) == 1
    err = capsys.readouterr().err
    assert "cannot be judged" in err
    assert "CO-AUTHOR TRAILER LAW" not in err


def _probe_cases() -> list[tuple[str, int]]:
    """One case per declared probe domain, exact and subdomain, plus the shape edges."""
    cases = [
        shape
        for domain in gate._PROBE_DOMAINS
        for shape in ((f"probe@{domain}", 1), (f"probe@sub.{domain}", 1))
    ]
    return cases + [("gate@example.invalid.", 1), ("gate@notexample.invalid", 0), ("owner@crawlutron.dev", 0)]


#: The reserved probe domains, pinned here independently of the gate's own tuple: the
#: per-domain rows are generated FROM it, so only this equality row can see a deletion.
DECLARED_PROBE_DOMAINS = ("example.invalid", "example.test", "example.com", "example.net", "example.org")


@pytest.mark.parametrize(("email", "expected"), _probe_cases())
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


def test_the_declared_probe_domain_roster_equals_the_gate_tuple() -> None:
    """The pinned roster and the gate's tuple are one fact with two derivations."""
    assert gate._PROBE_DOMAINS == DECLARED_PROBE_DOMAINS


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


@pytest.mark.parametrize(
    "email",
    ["gate@example.invalid ", "gate@example.invalid\t", " gate@example.invalid\n"],
    ids=["trailing-space", "trailing-tab", "surrounding"],
)
def test_a_whitespace_padded_probe_author_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    email: str,
) -> None:
    """GIT_AUTHOR_EMAIL is read verbatim, so padding must not slip the probe law.

    git trims the config identity, but the hook env is inherited as-is; mutant:
    drop the ``.strip()`` in ``_probe_domain`` and these rows admit the probe.
    """
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", email)
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(CITED, encoding="utf-8")
    assert gate.main([str(message)]) == 1
    assert "PROBE-AUTHOR LAW" in capsys.readouterr().err
