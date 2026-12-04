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


try:
    remote = [
        line.split("refs/heads/", 1)[1]
        for line in sh("git", "ls-remote", "--heads", "origin", "refs/heads/work/*").splitlines()
        if "refs/heads/work/" in line
    ]
    prs = json.loads(
        sh("gh", "pr", "list", "--state", "all", "--limit", "400", "--json", "number,state,headRefName")
    )
except Unverifiable as exc:
    print(f"delivery-gate: FAILED — cannot verify delivery state in {repo}: {exc}")
    raise SystemExit(1) from exc
except ValueError as exc:
    print(f"delivery-gate: FAILED — gh printed unparseable JSON: {exc}")
    raise SystemExit(1) from exc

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
# Any open PR reds this gate by design: it is a delivery-stall detector, so a
# cohort sitting unmerged is a failure even when every branch has a PR.
raise SystemExit(1 if orphans or by_state["OPEN"] else 0)
PYEOF
