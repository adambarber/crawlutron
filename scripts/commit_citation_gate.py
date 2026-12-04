"""Commit-msg gate, two laws, one chokepoint (#561): every commit cites ``#<number>``; every subject is a
Conventional Commit ``type(scope): ...`` with type in _TYPES. A breaking-feat commit touching
crawl_policy.py must bump POLICY_SCHEMA_VERSION in the same commit. Refusals name which law fired.
"""

from __future__ import annotations

import re
import subprocess
import sys

from tests._release_git import git_env

_TYPES = ("feat", "fix", "docs", "chore", "refactor", "test", "build", "ci", "perf")
_SUBJECT = re.compile(rf"^({'|'.join(_TYPES)})(\([^()\s]+\))?!?: \S")
_CITATION = re.compile(r"#\d+\b")
_BREAKING_FEAT = re.compile(r"^feat(\([^()\s]+\))?!:", re.MULTILINE)
_POLICY_PATH = "packages/core/src/crawlutron/models/crawl_policy.py"
_ADDED_DECL = re.compile(r'^\+POLICY_SCHEMA_VERSION\s*=\s*"([^"]*)"', re.MULTILINE)
_REMOVED_DECL = re.compile(r'^-POLICY_SCHEMA_VERSION\s*=\s*"([^"]*)"', re.MULTILINE)
_DIFF_CMD = ("git", "diff", "--cached", "--name-only")
_PATCH_CMD = ("git", "diff", "--cached", "--", _POLICY_PATH)
_GIT_FAILURES = (OSError, subprocess.SubprocessError)


def _git(argv: tuple[str, ...]) -> str:
    """One query about this repository's staged tree, in a hermetic environment."""
    return subprocess.run(argv, capture_output=True, text=True, check=True, timeout=10, env=git_env()).stdout


def _diff_paths() -> list[str]:
    """Every path this commit touches, including a repository's first commit."""
    return _git(_DIFF_CMD).split()


def _schema_bumped() -> bool:
    """True when the staged patch adds a schema-version value."""
    out = _git(_PATCH_CMD)
    added, removed = _ADDED_DECL.findall(out), _REMOVED_DECL.findall(out)
    return bool(added) and (not removed or added[-1] != removed[-1])


def _unverifiable(message_path: str, error: Exception) -> int:
    """Refuse: a gate that cannot see the tree must never pass it (#1857)."""
    print(
        f"commit_citation_gate: {message_path} violates the VERIFY LAW: git could not "
        f"describe the staged tree ({error}), so 'nothing changed' was never answerable; "
        "the schema law cannot be answered, so this commit is refused",
        file=sys.stderr,
    )
    return 1


def main(argv: list[str]) -> int:
    """Fail when the message breaks a law; the refusal names the law."""
    if len(argv) != 1:
        print("usage: python -m scripts.commit_citation_gate <commit-msg-file>", file=sys.stderr)
        return 2
    try:
        with open(argv[0], encoding="utf-8") as handle:
            message = handle.read()
    except OSError as error:
        print(f"commit_citation_gate: cannot read {argv[0]}: {error}", file=sys.stderr)
        return 2
    if not _CITATION.search(message):
        print(
            f"commit_citation_gate: {argv[0]} violates the CITATION LAW: it cites no issue; "
            "add 'Closes #<number>' (repo rule: every commit cites an issue)",
            file=sys.stderr,
        )
        return 1
    subject = message.splitlines()[0] if message.splitlines() else ""
    if not _SUBJECT.search(subject):
        print(
            f"commit_citation_gate: {argv[0]} violates the COMMIT-FORMAT LAW: subject "
            f"'{subject}' is not a Conventional Commit; use 'type(scope): ...' with type in "
            f"{', '.join(_TYPES)} (scope optional; #561)",
            file=sys.stderr,
        )
        return 1
    try:
        holds = _POLICY_PATH not in _diff_paths() or (not _BREAKING_FEAT.search(subject) or _schema_bumped())
    except _GIT_FAILURES as error:
        return _unverifiable(argv[0], error)
    if not holds:
        print(
            f"commit_citation_gate: {argv[0]} violates the SCHEMA LAW: a breaking feat "
            f"touching {_POLICY_PATH} must bump POLICY_SCHEMA_VERSION in the same commit (#561)",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
