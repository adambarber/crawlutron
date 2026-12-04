#!/usr/bin/env bash
# Delivery gate: a pushed work branch with no PR is invisible to CI and to every
# reviewer. Reports orphans (never opened a PR) separately from abandoned
# branches (PR closed unmerged), and fails only on orphans and open PRs.
set -uo pipefail
REPO="${REPO:-/Users/adambarber/Projects/crawlutron}"
PY="$REPO/.venv/bin/python"

"$PY" - "$REPO" <<'PYEOF'
import json
import subprocess
import sys

repo = sys.argv[1]


def sh(*args: str) -> str:
    return subprocess.run(args, cwd=repo, capture_output=True, text=True).stdout.strip()


remote = [
    line.split("refs/heads/", 1)[1]
    for line in sh("git", "ls-remote", "--heads", "origin", "refs/heads/work/*").splitlines()
    if "refs/heads/work/" in line
]
prs = json.loads(sh("gh", "pr", "list", "--state", "all", "--limit", "400", "--json", "number,state,headRefName") or "[]")
by_state: dict[str, set[str]] = {"OPEN": set(), "MERGED": set(), "CLOSED": set()}
for pr in prs:
    by_state.setdefault(pr["state"], set()).add(pr["headRefName"])

covered = by_state["OPEN"] | by_state["MERGED"]
orphans = sorted(b for b in remote if b not in covered and b not in by_state["CLOSED"])
abandoned = sorted(b for b in remote if b in by_state["CLOSED"])

print(f"delivery-gate: {len(remote)} pushed work branches · {len(by_state['OPEN'])} open PRs · "
      f"{len(orphans)} orphaned · {len(abandoned)} abandoned")
for branch in orphans:
    print(f"  ORPHAN     {branch} — pushed, never had a PR, CI never ran")
for branch in abandoned:
    print(f"  ABANDONED  {branch} — PR closed unmerged")
raise SystemExit(1 if orphans or by_state["OPEN"] else 0)
PYEOF
