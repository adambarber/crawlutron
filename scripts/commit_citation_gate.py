"""Commit-msg gate, two laws, one chokepoint (#561): every commit cites ``#<number>``; every subject is a
Conventional Commit ``type(scope): ...`` with type in _TYPES. A breaking-feat commit staging
crawl_policy.py must bump POLICY_SCHEMA_VERSION in the same commit. Refusals name which law fired.
"""

from __future__ import annotations

import re
import sys

from scripts.git_files import run_git

_TYPES = ("feat", "fix", "docs", "chore", "refactor", "test", "build", "ci", "perf")
_SUBJECT = re.compile(rf"^({'|'.join(_TYPES)})(\([^()\s]+\))?!?: \S")
_CITATION = re.compile(r"#\d+\b")
_BREAKING_FEAT = re.compile(r"^feat(\([^()\s]+\))?!:", re.MULTILINE)
_POLICY_PATH = "packages/core/src/crawlutron/models/crawl_policy.py"
_ADDED_DECL = re.compile(r'^\+POLICY_SCHEMA_VERSION\s*=\s*"([^"]*)"', re.MULTILINE)
_REMOVED_DECL = re.compile(r'^-POLICY_SCHEMA_VERSION\s*=\s*"([^"]*)"', re.MULTILINE)
# The staged tree IS the commit being described; reading HEAD instead described the
# previous commit and died outright on an unborn HEAD (#1858).
_DIFF_CMD = ("diff", "--name-only", "--cached")
_PATCH_CMD = ("diff", "--cached", "--", _POLICY_PATH)


def _diff_paths() -> list[str] | None:
    """Staged paths, or None when git did not answer; a failure is never an empty diff."""
    output = run_git(*_DIFF_CMD, keep_index=True)
    if output is None:
        return None
    return [name for name in output.decode().split("\n") if name]


def _policy_patch() -> str | None:
    """The staged patch for the policy module, or None when git did not answer."""
    output = run_git(*_PATCH_CMD, keep_index=True)
    return None if output is None else output.decode()


def _schema_bumped(patch: str) -> bool:
    """True when the patch declares a schema value distinct from the one it removes."""
    added, removed = _ADDED_DECL.findall(patch), _REMOVED_DECL.findall(patch)
    return bool(added) and (not removed or added[-1] != removed[-1])


def _refuse_unanswered(message_path: str, command: tuple[str, ...]) -> int:
    """Refuse when git could not answer: silence is not evidence that nothing changed."""
    print(
        f"commit_citation_gate: {message_path} cannot be judged: `git {' '.join(command)}` "
        "did not answer, so the staged tree is unknown and no schema law can be evaluated "
        "(#1858); repair the git environment and commit again",
        file=sys.stderr,
    )
    return 1


def _refuse_unless_schema_bumps(message_path: str) -> int:
    """The schema law, failing closed on every git failure (#1858)."""
    paths = _diff_paths()
    if paths is None:
        return _refuse_unanswered(message_path, _DIFF_CMD)
    if _POLICY_PATH not in paths:
        return 0
    patch = _policy_patch()
    if patch is None:
        return _refuse_unanswered(message_path, _PATCH_CMD)
    if _schema_bumped(patch):
        return 0
    print(
        f"commit_citation_gate: {message_path} violates the SCHEMA LAW: a breaking feat "
        f"touching {_POLICY_PATH} must bump POLICY_SCHEMA_VERSION in the same commit (#561)",
        file=sys.stderr,
    )
    return 1


def _check_message(message: str, message_path: str) -> int:
    """Apply the citation and commit-format laws; the refusal names the law."""
    if not _CITATION.search(message):
        print(
            f"commit_citation_gate: {message_path} violates the CITATION LAW: it cites no issue; "
            "add 'Closes #<number>' (repo rule: every commit cites an issue)",
            file=sys.stderr,
        )
        return 1
    subject = message.splitlines()[0] if message.splitlines() else ""
    if not _SUBJECT.search(subject):
        print(
            f"commit_citation_gate: {message_path} violates the COMMIT-FORMAT LAW: subject "
            f"'{subject}' is not a Conventional Commit; use 'type(scope): ...' with type in "
            f"{', '.join(_TYPES)} (scope optional; #561)",
            file=sys.stderr,
        )
        return 1
    if _BREAKING_FEAT.search(subject):
        return _refuse_unless_schema_bumps(message_path)
    return 0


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
    return _check_message(message, argv[0])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
