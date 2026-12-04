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

repo = sys.argv[1]


class Unverifiable(Exception):
    """The delivery state could not be read; a clean report would be a lie."""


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


def checks(pr: dict[str, object]) -> int:
    """The number of check runs GitHub reports for the pull request's current head."""
    rollup = pr.get("statusCheckRollup")
    return len(rollup) if isinstance(rollup, list) else 0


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
    prs = json.loads(
        sh(
            "gh",
            "pr",
            "list",
            "--state",
            "all",
            "--limit",
            "400",
            "--json",
            "number,state,headRefName,mergeable,statusCheckRollup",
        )
    )
except Unverifiable as exc:
    print(f"delivery-gate: gh-unavailable — cannot sweep pull requests in {repo}: {exc}")
    raise SystemExit(2) from exc
except ValueError as exc:
    print(f"delivery-gate: gh-unavailable — gh printed unparseable JSON: {exc}")
    raise SystemExit(2) from exc

remote = sorted(head for head in heads if head.startswith("work/"))
by_state: dict[str, set[str]] = {"OPEN": set(), "MERGED": set(), "CLOSED": set()}
for pr in prs:
    by_state.setdefault(pr["state"], set()).add(pr["headRefName"])
open_prs = [pr for pr in prs if pr["state"] == "OPEN"]

if not open_prs:
    print(
        "delivery-gate: gh-unavailable — the sweep returned zero open pull requests; "
        "an empty answer cannot be told from a broken query"
    )
    raise SystemExit(2)
# Positive control: some PR must show a check run, or the probe cannot prove it reads CI.
if not any(checks(pr) for pr in open_prs):
    print(
        f"delivery-gate: gh-unavailable — none of {len(open_prs)} open pull requests carries "
        "a check run; the probe cannot prove it reads CI state at all"
    )
    raise SystemExit(2)

holes: list[dict[str, object]] = []
blocked: list[dict[str, object]] = []
unresolved: list[dict[str, object]] = []
for pr in open_prs:
    if pr["headRefName"] not in heads or checks(pr):
        continue
    mergeable = pr.get("mergeable")
    if mergeable == "MERGEABLE":
        holes.append(pr)
    elif mergeable == "CONFLICTING":
        blocked.append(pr)
    else:
        unresolved.append(pr)

orphans = sorted(
    b
    for b in remote
    if b not in by_state["OPEN"] and b not in by_state["MERGED"] and b not in by_state["CLOSED"]
)
abandoned = sorted(b for b in remote if b in by_state["CLOSED"])

print(
    f"delivery-gate: {len(remote)} pushed work branches · {len(by_state['OPEN'])} open PRs · "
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
