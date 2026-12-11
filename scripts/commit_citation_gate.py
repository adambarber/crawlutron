"""Commit-msg gate, five laws, one chokepoint (#561): citation, Conventional-Commit subject, no co-author
trailer, no probe author, and a POLICY_SCHEMA_VERSION bump for a breaking feat staging crawl_policy.py.
Refusals name which law fired.
"""

from __future__ import annotations

import os
import re
import sys

from scripts.git_files import run_git

_TYPES = ("feat", "fix", "docs", "chore", "refactor", "test", "build", "ci", "perf")
_SUBJECT = re.compile(rf"^({'|'.join(_TYPES)})(\([^()\s]+\))?!?: \S")
_CITATION = re.compile(r"#\d+\b")
# Cheap pre-filter only: git's own parser decides what is a trailer (#2164).
# [ \t], never \s: a newline between the key and its colon is not one trailer.
_CO_AUTHOR_CANDIDATE = re.compile(r"^[ \t]*co-authored-by[ \t]*:", re.IGNORECASE | re.MULTILINE)
_CO_AUTHOR_KEY = "co-authored-by"
# Reserved documentation domains: no real author can own one, so an author there is a probe.
_PROBE_DOMAINS = ("example.invalid", "example.test", "example.com", "example.net", "example.org")
_EMAIL = re.compile(r"<([^<>]+)>")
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


def _author_email() -> str | None:
    """The author email: the hook env when git exports it, else the identity git derives."""
    inherited = os.environ.get("GIT_AUTHOR_EMAIL")
    if inherited:
        return inherited
    identity = run_git("var", "GIT_AUTHOR_IDENT")
    if identity is None:
        return None
    match = _EMAIL.search(identity.decode())
    return match.group(1) if match else None


def _probe_domain(email: str) -> str | None:
    """The reserved probe domain ``email`` belongs to, or None for a real address.

    A DNS FQDN may carry a trailing dot (``gate@example.invalid.``) and the hook env is
    read verbatim, so surrounding whitespace and the root label are both stripped.
    """
    domain = email.rsplit("@", 1)[-1].strip().rstrip(".").lower()
    return next(
        (probe for probe in _PROBE_DOMAINS if domain == probe or domain.endswith(f".{probe}")),
        None,
    )


def _parsed_trailer_tokens(message: str) -> list[str] | None:
    """Git's parsed trailer keys, lowercased; None when git could not answer.

    Both parses run: a ``---`` divider hides trailers from each differently.
    """
    tokens: list[str] = []
    for extra in ((), ("--no-divider",)):
        parsed = run_git("interpret-trailers", "--parse", *extra, input=message.encode())
        if parsed is None:
            return None
        tokens.extend(
            line.split(":", 1)[0].strip().lower() for line in parsed.decode().splitlines() if ":" in line
        )
    return tokens


def _refuse_unparsed_trailers(message_path: str) -> int:
    """Refuse when git cannot parse the trailers: silence is not evidence of none."""
    print(
        f"commit_citation_gate: {message_path} cannot be judged: `git interpret-trailers "
        "--parse` did not answer, so the message's trailers are unknown and the no-co-author "
        "law cannot be evaluated (#2164); repair the git environment and commit again",
        file=sys.stderr,
    )
    return 1


def _refuse_co_author(message_path: str) -> int:
    """The no-co-author law: a trailer names an author the owner never authorized."""
    print(
        f"commit_citation_gate: {message_path} violates the CO-AUTHOR TRAILER LAW: the message "
        "carries a 'Co-authored-by:' trailer, and this repository authorizes no co-author "
        "(#2164: GitHub harvests branch authors into the squash trailer)",
        file=sys.stderr,
    )
    return 1


def _check_author(message_path: str) -> int:
    """The author law: a reserved probe identity, or none git could name, is refused."""
    email = _author_email()
    if email is None:
        print(
            f"commit_citation_gate: {message_path} cannot be judged: neither GIT_AUTHOR_EMAIL "
            "nor `git var GIT_AUTHOR_IDENT` named the commit author; repair the git environment "
            "and commit again (#2164)",
            file=sys.stderr,
        )
        return 1
    probe = _probe_domain(email)
    if probe is None:
        return 0
    print(
        f"commit_citation_gate: {message_path} violates the PROBE-AUTHOR LAW: the commit author "
        f"'{email}' is a probe identity ({probe}); commit under the repository owner's identity, "
        "never a gate probe (#2164)",
        file=sys.stderr,
    )
    return 1


def _check_message(message: str, message_path: str) -> int:
    """Apply the message laws; the refusal names the law."""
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
    if _CO_AUTHOR_CANDIDATE.search(message):
        tokens = _parsed_trailer_tokens(message)
        if tokens is None:
            return _refuse_unparsed_trailers(message_path)
        if _CO_AUTHOR_KEY in tokens:
            return _refuse_co_author(message_path)
    if _BREAKING_FEAT.search(subject):
        author = _check_author(message_path)
        if author:
            return author
        return _refuse_unless_schema_bumps(message_path)
    return _check_author(message_path)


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
