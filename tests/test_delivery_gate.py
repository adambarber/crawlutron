"""The delivery gate's local-only census: a branch that was never pushed is invisible remotely."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from scripts.executables import require_executable
from tests._delivery_gate_harness import (
    DELIVERY_GATE,
    OWNER,
    delivery_gate,
    pr,
    pushed_repo,
    two_sweep_shim,
)
from tests._gate_script_harness import gate_env, run_gate
from tests._subprocess_helpers import run_cmd

ANCHOR = "work/anchor"


def _git(repo: Path, *args: str) -> str:
    completed = run_cmd([require_executable("git"), "-C", str(repo), *args], env=gate_env(), check=True)
    return completed.stdout.strip()


def _anchored(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    """A repo whose one pushed branch has an open PR, so a non-empty sweep is the baseline."""
    return pushed_repo(tmp_path, [ANCHOR], seed=OWNER), pr(99, head=ANCHOR)


def _local_branch(repo: Path, name: str, *, commits: int = 1) -> str:
    """A branch that exists only locally, ``commits`` real commits past main."""
    _git(repo, "checkout", "-q", "-b", name, "main")
    for index in range(commits):
        changed = f"{name.replace('/', '_')}_{index}.txt"
        (repo / changed).write_text(f"{name}\n", encoding="utf-8")
        _git(repo, "add", changed)
        _git(repo, *OWNER, "commit", "-q", "-m", f"work on {name}")
    tip = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    return tip


def _land(repo: Path, name: str) -> str:
    """Squash ``name``'s content onto main without a PR, returning the squash commit."""
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--squash", name)
    _git(repo, *OWNER, "commit", "-q", "-m", f"land {name}")
    _git(repo, "push", "-q", "origin", "main")
    return _git(repo, "rev-parse", "HEAD")


def _merged(number: int, head: str, merge_commit: str) -> dict[str, object]:
    return {"number": number, "state": "MERGED", "headRefName": head, "mergeCommit": {"oid": merge_commit}}


def _landed_local(repo: Path, name: str, number: int) -> dict[str, object]:
    """Create a local-only branch, land its content by squash, and return its MERGED PR row."""
    _local_branch(repo, name)
    return _merged(number, name, _land(repo, name))


def _held(repo: Path, name: str) -> None:
    """Leave ``name`` checked out: the shape of a live writer's worktree."""
    _git(repo, "checkout", "-q", name)


def test_the_delivery_door_is_an_executable_script() -> None:
    """Mutant: invoking the door through /bin/sh hides the dash/bash split behind its shebang."""
    assert DELIVERY_GATE.name == "delivery_gate.sh"
    assert os.access(DELIVERY_GATE, os.X_OK), f"{DELIVERY_GATE} must be executable"


def test_an_unpushed_local_branch_with_no_pr_is_a_true_orphan(tmp_path: Path) -> None:
    """Mutant: a census sourced only from ls-remote never sees this branch."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/lost", commits=2)
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 1, completed.stdout
    assert "TRUE-ORPHAN work/lost" in completed.stdout, completed.stdout


def test_a_local_branch_whose_content_landed_without_a_pr_is_landed_diverged(tmp_path: Path) -> None:
    """Mutant: an ancestry-only content check calls this squash-landed branch lost work."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/diverged")
    _land(repo, "work/diverged")
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 0, completed.stdout
    assert "LANDED-DIVERGED work/diverged" in completed.stdout, completed.stdout
    assert "TRUE-ORPHAN" not in completed.stdout, completed.stdout


def test_a_local_branch_at_main_is_landed_not_lost(tmp_path: Path) -> None:
    """Mutant: judging by ahead-count alone calls a branch with no commits lost work."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/empty", commits=0)
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 0, completed.stdout
    assert "LANDED-DIVERGED work/empty" in completed.stdout, completed.stdout


def test_a_conflicting_local_branch_is_reported_not_silently_landed(tmp_path: Path) -> None:
    """Mutant: reading a conflicted merge as landed hides the branch in silence."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/clash")
    _git(repo, "checkout", "-q", "main")
    (repo / "work_clash_0.txt").write_text("main version\n", encoding="utf-8")
    _git(repo, "add", "work_clash_0.txt")
    _git(repo, *OWNER, "commit", "-q", "-m", "main edits the same file")
    _git(repo, "push", "-q", "origin", "main")
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 1, completed.stdout
    assert "TRUE-ORPHAN work/clash" in completed.stdout, completed.stdout
    assert "LANDED-DIVERGED" not in completed.stdout, completed.stdout


def test_a_squash_landed_local_branch_reports_its_merge_commit(tmp_path: Path) -> None:
    """Mutant: skipping the mergeCommit ancestry check cannot tell landed from merged-elsewhere."""
    repo, anchor = _anchored(tmp_path)
    landed = _landed_local(repo, "work/landed", 7)
    completed = delivery_gate(repo, [anchor, landed])
    assert completed.returncode == 0, completed.stdout
    assert "SQUASH-LANDED work/landed" in completed.stdout, completed.stdout


def _projecting_gh(root: Path, rows: list[dict[str, object]]) -> str:
    """A PATH whose gh answers each --json request with exactly the fields asked for.

    The shared canned shim ignores --json, so it cannot see a sweep that never
    requests a field its classifier reads; real gh projects, and so does this one.
    """
    bindir = root / "projecting"
    bindir.mkdir()
    for name in ("git", "dirname"):
        (bindir / name).symlink_to(require_executable(name))
    payload = bindir / "rows.json"
    payload.write_text(json.dumps(rows), encoding="utf-8")
    gh = bindir / "gh"
    gh.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"rows = json.loads(open({str(payload)!r}).read())\n"
        "args = sys.argv[1:]\n"
        "fields = args[args.index('--json') + 1].split(',')\n"
        "state = args[args.index('--state') + 1]\n"
        "kept = [\n"
        "    {key: row[key] for key in fields if key in row}\n"
        "    for row in rows\n"
        "    if state == 'all' or row.get('state') == state.upper()\n"
        "]\n"
        "print(json.dumps(kept))\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    return str(bindir)


def _diagnostic_git_shim(root: Path, payload: list[dict[str, object]]) -> str:
    """A PATH whose gh answers the sweep and whose git fails merge-base with a diagnostic."""
    bindir = Path(two_sweep_shim(root, payload, [row for row in payload if row["state"] == "OPEN"]))
    git = bindir / "git"
    git.unlink()
    git.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "merge-base" ]; then\n'
        "  printf '%s\\n' 'fatal: planted merge-base diagnostic' >&2\n"
        "  exit 1\n"
        "fi\n"
        f'exec {require_executable("git")} "$@"\n',
        encoding="utf-8",
    )
    git.chmod(0o755)
    return str(bindir)


def test_the_history_sweep_requests_the_merge_commit(tmp_path: Path) -> None:
    """Mutant: a history sweep that never asks for mergeCommit cannot verify a landing."""
    repo = pushed_repo(tmp_path, [], seed=OWNER)
    _local_branch(repo, "work/landed")
    squash = _land(repo, "work/landed")
    shim = _projecting_gh(tmp_path, [_merged(12, "work/landed", squash)])
    completed = run_gate(DELIVERY_GATE, cwd=repo, PATH=shim)
    assert completed.returncode == 0, completed.stdout
    assert "SQUASH-LANDED work/landed" in completed.stdout, completed.stdout
    assert "SQUASH-UNVERIFIED" not in completed.stdout, completed.stdout


def test_a_merged_pr_whose_merge_commit_is_off_main_is_unverified(tmp_path: Path) -> None:
    """Mutant: PR state alone calls this landed, but its merge commit is not on origin/main."""
    repo, anchor = _anchored(tmp_path)
    tip = _local_branch(repo, "work/stranded")
    completed = delivery_gate(repo, [anchor, _merged(8, "work/stranded", tip)])
    assert completed.returncode == 0, completed.stdout
    assert "SQUASH-UNVERIFIED work/stranded" in completed.stdout, completed.stdout
    assert "SQUASH-LANDED" not in completed.stdout, completed.stdout


def test_a_merged_pr_without_a_merge_commit_is_unverified(tmp_path: Path) -> None:
    """Mutant: a missing mergeCommit defaulting to landed would be a claim with no source."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/nomerge")
    merged = {"number": 9, "state": "MERGED", "headRefName": "work/nomerge"}
    completed = delivery_gate(repo, [anchor, merged])
    assert completed.returncode == 0, completed.stdout
    assert "SQUASH-UNVERIFIED work/nomerge" in completed.stdout, completed.stdout
    assert "no mergeCommit" in completed.stdout, completed.stdout


def test_a_diverged_tip_matched_to_a_landed_pr_is_squash_diverged(tmp_path: Path) -> None:
    """Mutant: matching a merged PR by branch name alone calls an unlanded tip landed."""
    repo, anchor = _anchored(tmp_path)
    tip = _local_branch(repo, "work/diverged")
    squash = _land(repo, "work/diverged")
    _git(repo, "checkout", "-q", "work/diverged")
    (repo / "after_merge.txt").write_text("unlanded\n", encoding="utf-8")
    _git(repo, "add", "after_merge.txt")
    _git(repo, *OWNER, "commit", "-q", "-m", "work after the merge")
    _git(repo, "checkout", "-q", "main")
    landed = {**_merged(60, "work/diverged", squash), "headRefOid": tip}
    completed = delivery_gate(repo, [anchor, landed])
    assert completed.returncode == 1, completed.stdout
    assert "SQUASH-DIVERGED work/diverged" in completed.stdout, completed.stdout
    assert "SQUASH-LANDED" not in completed.stdout, completed.stdout


def test_a_merged_pr_at_the_exact_tip_is_squash_landed(tmp_path: Path) -> None:
    """Mutant: dropping tip equality or the headRefOid field calls an exact-head merge lost."""
    repo = pushed_repo(tmp_path, [], seed=OWNER)
    _local_branch(repo, "work/exact")
    squash = _land(repo, "work/exact")
    _git(repo, "checkout", "-q", "work/exact")
    (repo / "tip_only.txt").write_text("tip moved\n", encoding="utf-8")
    _git(repo, "add", "tip_only.txt")
    _git(repo, *OWNER, "commit", "-q", "-m", "tip after the merge commit")
    tip = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    shim = _projecting_gh(tmp_path, [{**_merged(61, "work/exact", squash), "headRefOid": tip}])
    completed = run_gate(DELIVERY_GATE, cwd=repo, PATH=shim)
    assert completed.returncode == 0, completed.stdout
    assert "SQUASH-LANDED work/exact" in completed.stdout, completed.stdout
    assert "SQUASH-DIVERGED" not in completed.stdout, completed.stdout


def test_a_merge_commit_object_missing_locally_is_a_door_error(tmp_path: Path) -> None:
    """Mutant: exit 128 read as 'not an ancestor' claims a stale ref it never verified."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/unknown")
    merged = _merged(62, "work/unknown", "0" * 40)
    completed = delivery_gate(repo, [anchor, merged])
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "SQUASH-UNVERIFIED" not in completed.stdout, completed.stdout
    assert "not on origin/main" not in completed.stdout, completed.stdout


def test_a_merge_tree_object_error_is_a_door_error_not_a_verdict(tmp_path: Path) -> None:
    """Mutant: merge-tree's exit 128 read as 'not on main' calls a corrupt tip an orphan."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/corrupt")
    tree = _git(repo, "rev-parse", "work/corrupt^{tree}")
    (repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "TRUE-ORPHAN" not in completed.stdout, completed.stdout


def test_a_git_disagreement_with_a_diagnostic_is_a_door_error(tmp_path: Path) -> None:
    """Mutant: exit 1 carrying stderr read as 'not an ancestor' hides a broken git door."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/unreadable")
    shim = _diagnostic_git_shim(tmp_path, [anchor])
    completed = run_gate(DELIVERY_GATE, cwd=repo, PATH=shim)
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "TRUE-ORPHAN" not in completed.stdout, completed.stdout


def test_a_local_branch_with_only_a_closed_pr_is_abandoned(tmp_path: Path) -> None:
    """Mutant: treating a closed PR as open reds an abandoned branch as in flight."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/dropped")
    closed = {"number": 11, "state": "CLOSED", "headRefName": "work/dropped"}
    completed = delivery_gate(repo, [anchor, closed])
    assert completed.returncode == 0, completed.stdout
    assert "ABANDONED work/dropped (local-only)" in completed.stdout, completed.stdout


def test_a_local_branch_with_an_open_pr_is_in_flight_not_orphaned(tmp_path: Path) -> None:
    """Mutant: classifying by local-ness alone calls a live writer's branch lost work."""
    repo = pushed_repo(tmp_path, [], seed=OWNER)
    _local_branch(repo, "work/live")
    completed = delivery_gate(repo, [pr(3, head="work/live")])
    assert completed.returncode == 0, completed.stdout
    assert "IN-FLIGHT work/live" in completed.stdout, completed.stdout
    assert "TRUE-ORPHAN" not in completed.stdout, completed.stdout


def test_a_zero_commit_worktree_branch_is_in_flight_not_landed(tmp_path: Path) -> None:
    """Mutant: content comparison alone calls a fresh writer worktree landed-diverged."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/fresh", commits=0)
    _held(repo, "work/fresh")
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 0, completed.stdout
    assert "IN-FLIGHT-LOCAL work/fresh" in completed.stdout, completed.stdout
    assert "LANDED-DIVERGED" not in completed.stdout, completed.stdout


def test_a_live_writer_branch_is_in_flight_not_orphaned(tmp_path: Path) -> None:
    """Mutant: a branch a worktree holds is a live lane, not lost work."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/writing", commits=2)
    _held(repo, "work/writing")
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 0, completed.stdout
    assert "IN-FLIGHT-LOCAL work/writing" in completed.stdout, completed.stdout
    assert "TRUE-ORPHAN" not in completed.stdout, completed.stdout


@pytest.mark.parametrize("state_dir", ["rebase-merge", "rebase-apply"])
def test_a_rebasing_worktree_branch_is_in_flight_not_orphaned(tmp_path: Path, state_dir: str) -> None:
    """Mutant: a detached rebase HEAD hides the branch its writer is rewriting."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/rebasing", commits=2)
    _held(repo, "work/rebasing")
    _git(repo, "checkout", "-q", "--detach")
    state = repo / ".git" / state_dir
    state.mkdir()
    (state / "head-name").write_text("refs/heads/work/rebasing\n", encoding="utf-8")
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 0, completed.stdout
    assert "IN-FLIGHT-LOCAL work/rebasing" in completed.stdout, completed.stdout
    assert "TRUE-ORPHAN" not in completed.stdout, completed.stdout


def test_local_only_branches_at_the_cap_stay_quiet(tmp_path: Path) -> None:
    """Mutant: a cap compared with >= reds the allowed steady state of two branches."""
    repo, anchor = _anchored(tmp_path)
    landed = [_landed_local(repo, f"work/kept{index}", 10 + index) for index in range(2)]
    completed = delivery_gate(repo, [anchor, *landed])
    assert completed.returncode == 0, completed.stdout
    assert "local-only 2/2" in completed.stdout, completed.stdout


def test_local_only_branches_over_the_cap_warn_and_name_the_branches(tmp_path: Path) -> None:
    """Mutant: a cap default of 999, a dropped warning line, or a lost prefix hides the pile-up."""
    repo, anchor = _anchored(tmp_path)
    landed = [_landed_local(repo, f"work/pile{index}", 20 + index) for index in range(3)]
    completed = delivery_gate(repo, [anchor, *landed])
    assert completed.returncode == 0, completed.stdout
    assert "delivery-gate: WARNING LOCAL-ONLY 3 local work branches exceed the cap 2:" in completed.stdout
    for name in ("work/pile0", "work/pile1", "work/pile2"):
        assert name in completed.stdout, completed.stdout


def test_thirteen_local_branches_warn_but_never_fail_the_gate(tmp_path: Path) -> None:
    """Mutant: a cap below the six-lane dispatch capacity reds a normal working state."""
    repo, anchor = _anchored(tmp_path)
    for index in range(13):
        _local_branch(repo, f"work/lane{index}", commits=0)
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 0, completed.stdout
    assert "LOCAL-ONLY 13" in completed.stdout, completed.stdout
    assert "exceed the cap" in completed.stdout, completed.stdout


def test_the_local_only_cap_override_admits_three(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutant: ignoring the env override reds the configured allowance."""
    monkeypatch.setenv("DELIVERY_GATE_LOCAL_ONLY_ALLOWED", "3")
    repo, anchor = _anchored(tmp_path)
    landed = [_landed_local(repo, f"work/three{index}", 30 + index) for index in range(3)]
    completed = delivery_gate(repo, [anchor, *landed])
    assert completed.returncode == 0, completed.stdout
    assert "local-only 3/3" in completed.stdout, completed.stdout


def test_a_zero_cap_warns_about_the_only_local_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutant: a cap parsed but never compared leaves the zero boundary unreported."""
    monkeypatch.setenv("DELIVERY_GATE_LOCAL_ONLY_ALLOWED", "0")
    repo, anchor = _anchored(tmp_path)
    landed = [_landed_local(repo, "work/only", 50)]
    completed = delivery_gate(repo, [anchor, *landed])
    assert completed.returncode == 0, completed.stdout
    assert "LOCAL-ONLY 1" in completed.stdout, completed.stdout


@pytest.mark.parametrize("value", ["many", "-1"], ids=["not-an-integer", "negative"])
def test_an_unreadable_cap_override_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """A cap that cannot be read must not silently fall back to the default."""
    monkeypatch.setenv("DELIVERY_GATE_LOCAL_ONLY_ALLOWED", value)
    repo, anchor = _anchored(tmp_path)
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 1, completed.stdout
    assert "DELIVERY_GATE_LOCAL_ONLY_ALLOWED" in completed.stdout, completed.stdout


@pytest.mark.parametrize("value", ["3_0", "+3", "３"], ids=["underscore", "plus", "fullwidth"])
def test_a_lenient_cap_spelling_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Mutant: int() accepts underscore, sign and non-ASCII digit spellings as a cap."""
    monkeypatch.setenv("DELIVERY_GATE_LOCAL_ONLY_ALLOWED", value)
    repo, anchor = _anchored(tmp_path)
    completed = delivery_gate(repo, [anchor])
    assert completed.returncode == 1, completed.stdout
    assert "DELIVERY_GATE_LOCAL_ONLY_ALLOWED" in completed.stdout, completed.stdout


def test_a_pile_up_and_a_lost_branch_are_independent_signals(tmp_path: Path) -> None:
    """The aggregate breach and the per-branch orphan fire together in one sweep."""
    repo, anchor = _anchored(tmp_path)
    landed = [_landed_local(repo, f"work/settled{index}", 40 + index) for index in range(2)]
    _local_branch(repo, "work/lost")
    completed = delivery_gate(repo, [anchor, *landed])
    assert completed.returncode == 1, completed.stdout
    assert "TRUE-ORPHAN work/lost" in completed.stdout, completed.stdout
    assert "LOCAL-ONLY 3" in completed.stdout, completed.stdout


def test_a_packed_local_ref_is_still_censused(tmp_path: Path) -> None:
    """Mutant: a census that lists loose ref directories misses packed refs."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/packed")
    _git(repo, "pack-refs", "--all")
    completed = delivery_gate(repo, [anchor])
    assert "TRUE-ORPHAN work/packed" in completed.stdout, completed.stdout


def test_a_nested_local_branch_name_is_censused_whole(tmp_path: Path) -> None:
    """Mutant: splitting a ref on one slash truncates work/deep/topic to work."""
    repo, anchor = _anchored(tmp_path)
    _local_branch(repo, "work/deep/topic")
    completed = delivery_gate(repo, [anchor])
    assert "TRUE-ORPHAN work/deep/topic" in completed.stdout, completed.stdout


def test_a_pushed_branch_with_no_pr_stays_a_remote_orphan(tmp_path: Path) -> None:
    """Mutant: routing the remote census through the local classifier double-labels it."""
    repo = pushed_repo(tmp_path, ["work/orphan"], seed=OWNER)
    completed = delivery_gate(repo, [pr(99, head=ANCHOR)])
    assert completed.returncode == 1, completed.stdout
    assert "ORPHAN     work/orphan" in completed.stdout, completed.stdout
    assert "TRUE-ORPHAN" not in completed.stdout, completed.stdout


def test_unparseable_gh_json_is_gh_unavailable(tmp_path: Path) -> None:
    """Mutant: a json.loads ValueError escaping uncaught crashes instead of naming gh."""
    repo = pushed_repo(tmp_path, [ANCHOR], seed=OWNER)
    healthy = pr(99, head=ANCHOR)
    shim = two_sweep_shim(tmp_path, [healthy], [healthy])
    (Path(shim) / "history.json").write_text("not json", encoding="utf-8")
    completed = run_gate(DELIVERY_GATE, cwd=repo, PATH=shim)
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "unparseable JSON" in completed.stdout, completed.stdout


def test_an_open_sweep_with_a_drifted_state_is_gh_unavailable(tmp_path: Path) -> None:
    """Mutant: trusting the state field's shape lets a drifted vocabulary read as open."""
    repo = pushed_repo(tmp_path, [ANCHOR], seed=OWNER)
    healthy = pr(99, head=ANCHOR)
    drifted = {**healthy, "state": "OPENED"}
    completed = delivery_gate(repo, [healthy], open_prs=[drifted])
    assert completed.returncode == 2, completed.stdout
    assert "state vocabulary drifted" in completed.stdout, completed.stdout
