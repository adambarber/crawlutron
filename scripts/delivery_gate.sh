#!/usr/bin/env bash
# Delivery gate: a pushed work branch with no PR is invisible to CI and reviewers, so silence is failure.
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
import os
import re
import subprocess
import sys
from collections import Counter

#: The per-sweep item limit. Reaching it means the answer is truncated, not complete.
LIMIT = 1000
#: How many main commits the owner identity is derived from.
OWNER_HISTORY = 50
#: Steady-state local-only work branches: the active writer's and the landing candidate.
LOCAL_ONLY_DEFAULT = 2
#: The only accepted cap spelling: ASCII decimal digits, so int()'s leniency never decides.
_CAP_PATTERN = re.compile(r"[0-9]+")

repo = sys.argv[1]


class Unverifiable(Exception):
    """The delivery state could not be read; a clean report would be a lie."""


class CapReached(Unverifiable):
    """The sweep hit its item limit, so a PR past the cap would read as an orphan."""


class DoorError(Unverifiable):
    """A git query failed at the repository level; its answer is unknown, never false."""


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


#: Automation authors are never the owner: GitHub Apps are named ``<app>[bot]``.
_BOT_SUFFIX = "[bot]"
#: Service accounts that carry no ``[bot]`` suffix but are still automation.
_BOT_EMAILS = frozenset(
    {
        "noreply@github.com",
        "action@github.com",
        "github-actions@github.com",
        "renovate@whitesourcesoftware.com",
    }
)


def is_bot(name: str, email: str) -> bool:
    """True when an author identity is automation rather than a person."""
    return (
        name.strip().lower().endswith(_BOT_SUFFIX)
        or email.rsplit("@", 1)[0].lower().endswith(_BOT_SUFFIX)
        or email.lower() in _BOT_EMAILS
    )


def owner_identity() -> str:
    """The identity main's history carries: the most frequent human author address.

    The raw mode flips to whatever bot dominates a dependabot or CI burst, and then every
    owner commit reads foreign; automation is excluded before the mode is taken.
    """
    rows = sh("git", "log", "--format=%an%x09%ae", f"-{OWNER_HISTORY}", "origin/main").splitlines()
    if not rows:
        raise Unverifiable("origin/main carries no commit to derive the owner identity from")
    humans = [
        email
        for row in rows
        for name, email in [row.split("\t", 1)]
        if not is_bot(name, email)
    ]
    if not humans:
        raise Unverifiable(
            f"origin/main's last {OWNER_HISTORY} commits are all automation; "
            "there is no owner identity to derive"
        )
    ranked = Counter(humans).most_common()
    top_count = ranked[0][1]
    leaders = sorted(email for email, count in ranked if count == top_count)
    if len(leaders) > 1:
        raise Unverifiable(
            f"origin/main's last {OWNER_HISTORY} commits tie on the owner identity "
            f"({', '.join(leaders)}); there is no single owner to derive"
        )
    return leaders[0]


# Known evasions, documented not fixed: after a rebase-in origin/main..HEAD is empty and reads
# quiet, and an author equal to the derived owner is indistinguishable from the owner.
def foreign_authors(owner: str) -> list[str]:
    """Work commits on this branch authored outside ``owner``; a merge's author is the merger.

    Both evasions above under-report by construction: the census is a floor on foreign
    authorship, never a proof that none exists.
    """
    rows = sh("git", "log", "--no-merges", "--format=%h%x09%ae%x09%s", "origin/main..HEAD").splitlines()
    return [row for row in rows if row.split("\t")[1] != owner]


def git_verdict(*args: str) -> bool:
    """A yes/no git query's answer; a bad object is unverifiable, never a no."""
    completed = subprocess.run(("git", *args), cwd=repo, capture_output=True, text=True)
    if completed.returncode == 0:
        return True
    if completed.returncode == 1 and not completed.stderr.strip():
        return False
    detail = completed.stderr.strip() or completed.stdout.strip() or "no diagnostic output"
    raise DoorError(f"git {' '.join(args)} exited {completed.returncode}: {detail}")


def merge_commit_oid(pr: dict[str, object]) -> str | None:
    """The squash commit gh reported for a merged PR, or None when it cannot be verified."""
    commit = pr.get("mergeCommit")
    if isinstance(commit, dict):
        oid = commit.get("oid")
        if isinstance(oid, str) and oid:
            return oid
    return None


def content_on_main(tip: str) -> bool:
    """Best-effort: the branch's changes are already on origin/main.

    Ancestry sees fast-forward and merge landings; a squash rewrites the tip, so the
    fallback computes the branch's merge tree and compares it to main's tree.
    """
    if git_verdict("merge-base", "--is-ancestor", tip, "origin/main"):
        return True
    merged = subprocess.run(
        ("git", "merge-tree", "--write-tree", "origin/main", tip),
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if merged.returncode == 1 and not merged.stderr.strip():
        return False
    if merged.returncode != 0:
        detail = merged.stderr.strip() or merged.stdout.strip() or "no diagnostic output"
        raise DoorError(f"git merge-tree --write-tree origin/main {tip} exited {merged.returncode}: {detail}")
    return merged.stdout.splitlines()[0].strip() == sh("git", "rev-parse", "origin/main^{tree}")


def local_heads() -> dict[str, str]:
    """Local work/* branch tips, read through for-each-ref so packed refs are seen."""
    rows = sh("git", "for-each-ref", "--format=%(objectname)%09%(refname)", "refs/heads/work/")
    tips: dict[str, str] = {}
    for row in rows.splitlines():
        oid, _, ref = row.partition("\t")
        name = ref.removeprefix("refs/heads/")
        if oid and name.startswith("work/"):
            tips[name] = oid
    return tips


def checked_out_branches() -> set[str]:
    """Branches a worktree holds: attached ones, plus the branch a detached rebase rewrites."""
    held: set[str] = set()
    detached: list[str] = []
    path = ""
    for row in sh("git", "worktree", "list", "--porcelain").splitlines():
        if row.startswith("worktree "):
            path = row.removeprefix("worktree ")
        elif row.startswith("branch refs/heads/"):
            held.add(row.removeprefix("branch refs/heads/"))
        elif row == "detached":
            detached.append(path)
    for worktree in detached:
        held |= rebase_head(worktree)
    return held


def rebase_head(worktree: str) -> set[str]:
    """The branch a rebasing worktree is rewriting: a rebase detaches HEAD from it."""
    names: set[str] = set()
    for state in ("rebase-merge", "rebase-apply"):
        recorded = sh("git", "-C", worktree, "rev-parse", "--git-path", f"{state}/head-name")
        candidate = recorded if os.path.isabs(recorded) else os.path.join(worktree, recorded)
        if not os.path.isfile(candidate):
            continue
        with open(candidate, encoding="utf-8") as handle:
            name = handle.read().strip()
        if name.startswith("refs/heads/"):
            names.add(name.removeprefix("refs/heads/"))
    return names


def local_cap() -> int:
    """The local-only allowance; an unreadable override is refused, never defaulted away."""
    raw = os.environ.get("DELIVERY_GATE_LOCAL_ONLY_ALLOWED", "").strip()
    if not raw:
        return LOCAL_ONLY_DEFAULT
    if _CAP_PATTERN.fullmatch(raw) is None:
        raise Unverifiable(f"DELIVERY_GATE_LOCAL_ONLY_ALLOWED={raw!r} is not a decimal integer")
    return int(raw)


def classify_local(
    branch: str, tip: str, history: list[dict[str, object]], held: set[str]
) -> tuple[str, bool]:
    """One local-only row and its lost flag; a held branch is a live lane, never lost work."""
    prs = [pr for pr in history if pr.get("headRefName") == branch]
    opened = [pr for pr in prs if pr.get("state") == "OPEN"]
    if opened:
        return (
            f"IN-FLIGHT {branch} (local-only) — PR #{opened[0].get('number')} is open; "
            "a live writer is indistinguishable here",
            False,
        )
    merged = [pr for pr in prs if pr.get("state") == "MERGED"]
    if merged:
        number = merged[0].get("number")
        commit = merge_commit_oid(merged[0])
        if commit is None:
            return f"SQUASH-UNVERIFIED {branch} (local-only) — PR #{number} merged with no mergeCommit", False
        if not git_verdict("merge-base", "--is-ancestor", commit, "origin/main"):
            return (
                f"SQUASH-UNVERIFIED {branch} (local-only) — PR #{number} merged at {commit[:9]}, "
                "not on origin/main (stale ref?)",
                False,
            )
        head = merged[0].get("headRefOid")
        if (isinstance(head, str) and head == tip) or content_on_main(tip):
            return f"SQUASH-LANDED {branch} (local-only) — PR #{number} merged at {commit[:9]}", False
        return (
            f"SQUASH-DIVERGED {branch} (local-only) — PR #{number} merged at {commit[:9]}, "
            f"but the tip {tip[:9]} carries commits the PR never saw",
            True,
        )
    if prs:
        return f"ABANDONED {branch} (local-only) — PR #{prs[0].get('number')} closed unmerged", False
    if branch in held:
        return (
            f"IN-FLIGHT-LOCAL {branch} (local-only) — held by a worktree; "
            "a live writer is indistinguishable from a stalled one here",
            False,
        )
    if content_on_main(tip):
        return f"LANDED-DIVERGED {branch} (local-only) — content on main, no PR", False
    return f"TRUE-ORPHAN {branch} (local-only) — unpushed, no PR, content absent from main", True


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
    history = sweep("number,state,headRefName,mergeCommit,headRefOid", "all")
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

# A branch commit authored by a gate probe becomes a co-author trailer at squash time
# (the #2164 incident), so the author census runs beside the delivery census.
try:
    owner = owner_identity()
    foreign = foreign_authors(owner)
except Unverifiable as exc:
    print(f"delivery-gate: FAILED — cannot verify commit authorship in {repo}: {exc}")
    raise SystemExit(1) from exc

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

# --- local-only census: the branches the remote sweep above can never see ---
try:
    local_tips = local_heads()
    held = checked_out_branches()
except Unverifiable as exc:
    print(f"delivery-gate: FAILED — cannot read local work branches in {repo}: {exc}")
    raise SystemExit(1) from exc
try:
    cap = local_cap()
except Unverifiable as exc:
    print(f"delivery-gate: FAILED — cannot read the local-only allowance: {exc}")
    raise SystemExit(1) from exc
local_only = sorted(branch for branch in local_tips if branch not in heads)
local_rows: list[str] = []
true_orphans: list[str] = []
try:
    for branch in local_only:
        row, lost = classify_local(branch, local_tips[branch], history, held)
        local_rows.append(row)
        if lost:
            true_orphans.append(branch)
except DoorError as exc:
    print(f"delivery-gate: gh-unavailable — cannot verify local work branch ancestry in {repo}: {exc}")
    raise SystemExit(2) from exc
except Unverifiable as exc:
    print(f"delivery-gate: FAILED — cannot classify local work branches in {repo}: {exc}")
    raise SystemExit(1) from exc
over_cap = len(local_only) > cap

print(
    f"delivery-gate: {len(remote)} pushed work branches · {len(open_prs)} open PRs · "
    f"{len(orphans)} orphaned · {len(abandoned)} abandoned · "
    f"{len(holes)} NO-CI-MERGEABLE · {len(blocked)} CI-BLOCKED-BY-CONFLICT · "
    f"{len(unresolved)} CI-UNVERIFIED · {len(foreign)} foreign-authored"
)
for branch in orphans:
    print(f"  ORPHAN     {branch} — pushed, never had a PR, CI never ran")
for branch in abandoned:
    print(f"  ABANDONED  {branch} — PR closed unmerged")
for row in foreign:
    print(f"  AUTHOR     {row} — not the identity main carries ({owner})")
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
for row in local_rows:
    print(f"  {row}")
if over_cap:
    print(
        f"delivery-gate: WARNING LOCAL-ONLY {len(local_only)} local work branches exceed the cap "
        f"{cap}: {', '.join(local_only)}"
    )
else:
    print(f"delivery-gate: local-only {len(local_only)}/{cap} allowed: {', '.join(local_only) or 'none'}")
# A mergeable PR with no CI is a proven hole; a conflicted one is a rebase away, so it is
# reported rather than fatal. The cap warns: six live lanes exceed it and TRUE-ORPHAN is loss.
raise SystemExit(1 if orphans or holes or foreign or true_orphans else 0)
PYEOF
