"""Tag issues through `gh`: the door the workflow and a human run both call.

Everything is decided by :mod:`scripts.labels_manifest`; this module reads the
repository and writes only what a decision allows.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence

from scripts.labels_manifest import (
    Manifest,
    Refusal,
    alias_carriers,
    aliases,
    load_config,
    milestone_prefix,
    missing_fields,
    plan_issue,
    specs,
    sync_plan,
)

Runner = Callable[[Sequence[str]], str]
_RETRIES = 3
_BACKOFF_SECONDS = 0.2
_TRANSIENT = (
    "rate limit",
    "timed out",
    "connection reset",
    "HTTP 50",
    "status 50",
    "502 Bad Gateway",
    "503 Service",
    "504 Gateway",
)

#: A `gh` call that failed in a way the tool must report rather than retry.
GhError = RuntimeError


def label_names(raw: object) -> frozenset[str]:
    """The names of the label objects in a `--json labels` payload."""
    if not isinstance(raw, list):
        raise Refusal("the issue's label payload is not a list; a removal decision cannot be trusted")
    names: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise Refusal("an issue label entry is not an object with a name")
        names.add(entry["name"])
    return frozenset(names)


def _issue(payload: object) -> tuple[int, str, str, frozenset[str]]:
    """(number, title, body, labels); a pull request is refused, never tagged."""
    parsed = _issue_or_none(payload)
    if parsed is None:
        raise Refusal("that number is a pull request; the tagger writes issue labels only")
    return parsed


def _issue_or_none(payload: object) -> tuple[int, str, str, frozenset[str]] | None:
    """(number, title, body, labels), or None when the payload is a pull request."""
    if not isinstance(payload, dict):
        raise Refusal("issue payload is not an object")
    if "pull_request" in payload:
        return None
    number = payload.get("number")
    if not isinstance(number, int) or isinstance(number, bool):
        raise Refusal("issue payload names no issue number")
    return (
        number,
        str(payload.get("title") or ""),
        str(payload.get("body") or ""),
        label_names(payload.get("labels")),
    )


def run_gh(argv: Sequence[str]) -> str:
    """Run one `gh` invocation with a token in the environment, never in argv."""
    executable = shutil.which("gh")
    if executable is None:
        raise Refusal("gh is not installed; the tagger reads and writes through it")
    try:
        completed = subprocess.run(
            [executable, *argv], capture_output=True, text=True, check=False, timeout=120
        )
    except subprocess.TimeoutExpired as error:
        raise GhError(f"gh timed out after 120s: {error}") from error
    if completed.returncode != 0:
        raise GhError((completed.stderr or completed.stdout or "gh failed").strip())
    return completed.stdout


def gh_call(runner: Runner, argv: Sequence[str]) -> str:
    """Run a call, retrying only a transient failure and never a refusal."""
    last = ""
    for attempt in range(_RETRIES):
        try:
            return runner(argv)
        except GhError as error:
            last = str(error)
            if not any(marker in last for marker in _TRANSIENT):
                raise
            if attempt + 1 < _RETRIES:
                time.sleep(_BACKOFF_SECONDS * (attempt + 1))
    raise GhError(f"gave up after {_RETRIES} attempts: {last}")


def gh_payload(runner: Runner, argv: Sequence[str]) -> object:
    """A call's stdout as parsed JSON, refusing a response that is not JSON."""
    try:
        return json.loads(gh_call(runner, argv))
    except json.JSONDecodeError as error:
        raise Refusal(f"gh returned a response that is not JSON: {error}") from error


def issue_pages(runner: Runner) -> list[object]:
    """Every page of the issue listing, refusing a payload that is not a page list."""
    argv = ["api", "--paginate", "--slurp", "repos/{owner}/{repo}/issues?state=all&per_page=100"]
    pages = gh_payload(runner, argv)
    if not isinstance(pages, list):
        raise Refusal("the issue listing is not a page list; no census can be trusted")
    return pages


def _fetch_issues(runner: Runner) -> list[tuple[int, str, str, frozenset[str]]]:
    """Every issue in the repository, pull requests excluded at the source."""
    issues: list[tuple[int, str, str, frozenset[str]]] = []
    for page in issue_pages(runner):
        if not isinstance(page, list):
            raise Refusal("an issue page is not a list")
        for payload in page:
            parsed = _issue_or_none(payload)
            if parsed is not None:
                issues.append(parsed)
    return issues


def guarded(run: Callable[[], int]) -> int:
    """Run one dispatch, turning a refusal or a `gh` failure into exit 2 with its text."""
    try:
        return run()
    except (Refusal, GhError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2


def repo_labels(runner: Runner) -> dict[str, tuple[str, str]]:
    """The repository's label objects, keyed by name."""
    argv = ["label", "list", "--limit", "500", "--json", "name,color,description"]
    payload = gh_payload(runner, argv)
    if not isinstance(payload, list):
        raise Refusal("the label listing is not a list")
    labels: dict[str, tuple[str, str]] = {}
    for entry in payload:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise Refusal("a label entry is not an object with a name")
        labels[entry["name"]] = (str(entry.get("color") or ""), str(entry.get("description") or ""))
    return labels


def _line(number: int, add: frozenset[str], remove: frozenset[str]) -> str:
    """The one printed line a plan renders as, for the reviewed dry-run diff."""
    added = ",".join(sorted(add))
    removed = ",".join(sorted(remove))
    if removed:
        return f"#{number} +{added} -{removed}"
    return f"#{number} +{added}"


def _apply(dry_run: bool, runner: Runner, number: int, add: frozenset[str], remove: frozenset[str]) -> bool:
    """Write one plan's additions and removals; a dry run prints and writes nothing."""
    if not add and not remove:
        return False
    print(_line(number, add, remove))
    if dry_run:
        return True
    argv = ["issue", "edit", str(number)]
    if add:
        argv += ["--add-label", ",".join(sorted(add))]
    if remove:
        argv += ["--remove-label", ",".join(sorted(remove))]
    gh_call(runner, argv)
    return True


def _report_unknown(unknown: list[str]) -> None:
    """Print the distinct tokens no vocabulary owns, with how often they occur."""
    counts = Counter(unknown)
    if counts:
        rendered = ", ".join(f"{token} x{count}" for token, count in sorted(counts.items()))
        print(f"unknown tokens: {len(counts)} distinct ({rendered})")


def _report_remedies(remedies: Sequence[str]) -> None:
    """Print the concrete step for each field the issue's own text never names."""
    for remedy in remedies:
        print(f"remedy: {remedy}")


def _census(manifest: Manifest, dry_run: bool, runner: Runner) -> int:
    """Diff every issue against the vocabulary, then write each plan or only print it."""
    issues = _fetch_issues(runner)
    plans = [
        plan_issue(number=number, title=title, body=body, labels=labels, manifest=manifest)
        for number, title, body, labels in issues
    ]
    unknown: list[str] = []
    for plan in plans:
        unknown.extend(plan[3])
    changed = [plan for plan in plans if plan[1] or plan[2]]
    written = sum(1 for plan in changed if _apply(dry_run, runner, *plan[:3]))
    _report_unknown(unknown)
    gaps = sum(
        1
        for number, title, body, labels in issues
        if missing_fields(title=title, body=body, manifest=manifest)
    )
    if gaps:
        print(f"gaps: {gaps} issues name no value for a field; labels --issue N prints the remedy")
    verb = "would change" if dry_run else "written"
    aliased = sum(1 for plan in changed if plan[2])
    print(
        f"census: {len(issues)} issues read; {written} {verb}; {aliased} with aliases; "
        f"{len(issues) - len(changed)} already canonical"
    )
    return 1 if dry_run and written else 0


def _sync_step(dry_run: bool, runner: Runner, argv: Sequence[str]) -> None:
    """One label-object change: printed on a dry run, executed otherwise."""
    print(" ".join(argv))
    if not dry_run:
        gh_call(runner, argv)


def _sync_repo(manifest: Manifest, dry_run: bool, runner: Runner, confirmed: bool) -> int:
    """Reconcile the repository's label objects with the allow-list."""
    repo = repo_labels(runner)
    retired = frozenset(name for name in repo if name.startswith(milestone_prefix(manifest)))
    corpus = [labels for *_rest, labels in _fetch_issues(runner)] if aliases(manifest) or retired else []
    carried = {name: sum(1 for labels in corpus if name in labels) for name in sorted(retired)}
    create, update, delete = sync_plan(
        repo, manifest, alias_carriers(manifest, corpus), retired_carriers=carried
    )
    if delete and not (dry_run or confirmed):
        raise Refusal(f"{len(delete)} labels would be deleted: {sorted(delete)}; rerun with --yes")
    for verb, names in (("create", create), ("edit", update)):
        for name in sorted(names):
            color, description = specs(manifest)[name]
            _sync_step(dry_run, runner, ["label", verb, name, "--color", color, "-d", description])
    for name in sorted(delete):
        _sync_step(dry_run, runner, ["label", "delete", name, "--yes"])
    print(f"sync: {len(repo)} labels read; {len(create)} create; {len(update)} update; {len(delete)} delete")
    return 1 if create or update or delete else 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Exactly one mode, each with a dry run that writes nothing."""
    parser = argparse.ArgumentParser(prog="labels", description="Tag crawlutron issues from one manifest.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--issue", type=int, metavar="N", help="tag one issue by number")
    mode.add_argument("--all", action="store_true", help="diff every issue against the vocabulary")
    mode.add_argument("--sync-repo", action="store_true", help="reconcile the repo's label objects")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    parser.add_argument("--yes", action="store_true", help="confirm the label deletions a sync would make")
    return parser.parse_args(argv)


def _dispatch(args: argparse.Namespace, runner: Runner) -> int:
    """Route one parsed invocation to its mode."""
    manifest = load_config()
    if args.sync_repo:
        return _sync_repo(manifest, args.dry_run, runner, args.yes)
    if args.issue is not None:
        argv = ["api", f"repos/{{owner}}/{{repo}}/issues/{args.issue}"]
        number, title, body, labels = _issue(gh_payload(runner, argv))
        plan = plan_issue(number=number, title=title, body=body, labels=labels, manifest=manifest)
        _report_unknown(list(plan[3]))
        _report_remedies(missing_fields(title=title, body=body, manifest=manifest))
        written = _apply(args.dry_run, runner, *plan[:3])
        return 1 if args.dry_run and written else 0
    return _census(manifest, args.dry_run, runner)


def main(argv: Sequence[str] | None = None, runner: Runner | None = None) -> int:
    """Run one invocation; a refusal or a `gh` failure is reported, never swallowed."""
    args = _parse_args(argv)
    return guarded(lambda: _dispatch(args, runner or run_gh))


if __name__ == "__main__":
    raise SystemExit(main())
