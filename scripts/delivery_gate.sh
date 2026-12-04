#!/usr/bin/env bash
# Delivery gate: a pushed work branch with no PR is invisible to CI and to every
# reviewer. An unverifiable state is a FAILED state, never a clean one.
set -uo pipefail
# The root is derived from the checkout under test, so the gate runs in any worktree.
REPO="${REPO:-$(git rev-parse --show-toplevel 2>/dev/null)}"
PY="$(cd "$(dirname "$0")/.." && pwd)/.venv/bin/python"
if [ -z "$REPO" ]; then
  echo "delivery-gate: FAILED — cannot derive the repo root (git rev-parse --show-toplevel)"
  exit 1
fi

"$PY" - "$REPO" <<'PYEOF'
import json
import subprocess
import sys

#: The per-sweep item limit. Reaching it means the answer is truncated, not complete.
LIMIT = 1000

repo = sys.argv[1]


class Unverifiable(Exception):
    """The delivery state could not be read; a clean report would be a lie."""


class CapReached(Unverifiable):
    """The sweep hit its item limit, so a PR past the cap would read as an orphan."""


def sh(*args: str) -> str:
    """A read-only query whose non-zero exit is a failed verification, never empty output."""
    try:
        completed = subprocess.run(args, cwd=repo, capture_output=True, text=True)
    except OSError as exc:
        raise Unverifiable(f"{' '.join(args)} could not run: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or "no diagnostic output"
        raise Unverifiable(f"{' '.join(args)} exited {completed.returncode}: {detail}")
    return completed.stdout.strip()


def sweep(fields: str, state: str) -> list[dict[str, object]]:
    """One PR sweep; full history and the CI-bearing open set are deliberately separate queries."""
    try:
        rows = json.loads(
            sh("gh", "pr", "list", "--state", state, "--limit", str(LIMIT), "--json", fields)
        )
    except ValueError as exc:
        raise Unverifiable(f"gh printed unparseable JSON for --state {state}: {exc}") from exc
    if not isinstance(rows, list):
        raise Unverifiable(f"gh printed {type(rows).__name__}, not a list, for --state {state}")
    if len(rows) >= LIMIT:
        raise CapReached(
            f"--state {state} returned {len(rows)} pull requests at the {LIMIT} query cap; "
            "a PR past the cap would be reported as an orphan"
        )
    return rows


def checks(pr: dict[str, object]) -> int:
    """The number of check runs GitHub reports for the pull request's current head."""
    rollup = pr.get("statusCheckRollup")
    return len(rollup) if isinstance(rollup, list) else 0


def mergeability(pr: dict[str, object]) -> str:
    """One PR's mergeability: the bulk sweep says UNKNOWN until GitHub computes it."""
    try:
        payload = json.loads(sh("gh", "pr", "view", str(pr["number"]), "--json", "mergeable"))
    except ValueError as exc:
        raise Unverifiable(f"gh pr view {pr['number']} printed unparseable JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise Unverifiable(f"gh pr view {pr['number']} printed {type(payload).__name__}, not an object")
    value = payload.get("mergeable")
    return value if isinstance(value, str) else "UNKNOWN"


try:
    heads = {
        line.split("refs/heads/", 1)[1]
        for line in sh("git", "ls-remote", "--heads", "origin").splitlines()
        if "refs/heads/" in line
    }
except Unverifiable as exc:
    print(f"delivery-gate: FAILED — cannot verify delivery state in {repo}: {exc}")
    raise SystemExit(1) from exc

try:
    history = sweep("number,state,headRefName", "all")
    open_prs = sweep("number,state,headRefName,mergeable,statusCheckRollup", "open")
except Unverifiable as exc:
    print(f"delivery-gate: gh-unavailable — cannot sweep pull requests in {repo}: {exc}")
    raise SystemExit(2) from exc

if not history and not open_prs:
    print(
        "delivery-gate: gh-unavailable — both sweeps returned zero pull requests; "
        "an empty answer cannot be told from a broken query"
    )
    raise SystemExit(2)
for pr in open_prs:
    if pr.get("state") != "OPEN":
        print(
            f"delivery-gate: gh-unavailable — the --state open sweep returned state "
            f"{pr.get('state')!r}; the state vocabulary drifted"
        )
        raise SystemExit(2)
    if "statusCheckRollup" not in pr:
        print(
            f"delivery-gate: gh-unavailable — PR #{pr.get('number')} carried no "
            "statusCheckRollup field; the CI projection is broken"
        )
        raise SystemExit(2)

# The two sweeps are independent derivations of who is open; disagreement is truncation.
history_open = {pr["headRefName"] for pr in history if pr.get("state") == "OPEN"}
open_heads = {pr["headRefName"] for pr in open_prs}
if history_open != open_heads:
    print(
        "delivery-gate: gh-unavailable — the two sweeps disagree on open heads: "
        f"{sorted(history_open ^ open_heads)}; one sweep is truncated or over-filtered"
    )
    raise SystemExit(2)

holes: list[dict[str, object]] = []
blocked: list[dict[str, object]] = []
unresolved: list[dict[str, object]] = []
try:
    for pr in open_prs:
        if pr["headRefName"] not in heads or checks(pr):
            continue
        mergeable = pr.get("mergeable")
        if mergeable not in ("MERGEABLE", "CONFLICTING"):
            mergeable = mergeability(pr)
            pr["mergeable"] = mergeable
        if mergeable == "MERGEABLE":
            holes.append(pr)
        elif mergeable == "CONFLICTING":
            blocked.append(pr)
        else:
            unresolved.append(pr)
except Unverifiable as exc:
    print(f"delivery-gate: gh-unavailable — cannot classify pull requests in {repo}: {exc}")
    raise SystemExit(2) from exc

remote = sorted(head for head in heads if head.startswith("work/"))
closed = {pr["headRefName"] for pr in history if pr.get("state") == "CLOSED"}
# Any PR, whatever its state, covers its branch: only a branch with no PR at all is an orphan.
covered = {pr["headRefName"] for pr in history}
orphans = sorted(b for b in remote if b not in covered)
abandoned = sorted(b for b in remote if b in closed)

print(
    f"delivery-gate: {len(remote)} pushed work branches · {len(open_prs)} open PRs · "
    f"{len(orphans)} orphaned · {len(abandoned)} abandoned · "
    f"{len(holes)} NO-CI-MERGEABLE · {len(blocked)} CI-BLOCKED-BY-CONFLICT · "
    f"{len(unresolved)} CI-UNVERIFIED"
)
for branch in orphans:
    print(f"  ORPHAN     {branch} — pushed, never had a PR, CI never ran")
for branch in abandoned:
    print(f"  ABANDONED  {branch} — PR closed unmerged")
for pr in holes:
    print(
        f"  NO-CI-MERGEABLE #{pr['number']} — {pr['headRefName']}: mergeable with zero "
        "check runs; GitHub never ran CI"
    )
for pr in blocked:
    print(
        f"  CI-BLOCKED-BY-CONFLICT #{pr['number']} — {pr['headRefName']}: conflicted, so the "
        "pull_request workflow never ran; a rebase triggers it"
    )
for pr in unresolved:
    print(
        f"  CI-UNVERIFIED #{pr['number']} — {pr['headRefName']}: zero checks and mergeability "
        f"{pr.get('mergeable')!r}"
    )
# A mergeable PR with no CI is a proven hole; a conflicted one is a rebase away, so it is
# reported rather than fatal and cannot drown the hole signal.
raise SystemExit(1 if orphans or holes else 0)
PYEOF
