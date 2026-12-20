"""The delivery gate must fail loudly: a false clean is worse than no gate."""

from __future__ import annotations

from pathlib import Path

from tests._delivery_gate_harness import DELIVERY_GATE, delivery_gate, pr, pushed_repo, scratch_repo
from tests._gate_script_harness import run_gate


def _resolve_unknown_gate(tmp_path: Path, resolve: str | None):
    """Run the delivery gate on one UNKNOWN-mergeability PR with the given resolve mode."""
    repo = pushed_repo(tmp_path, ["work/snag"])
    return delivery_gate(
        repo,
        [pr(9, head="work/snag", mergeable="UNKNOWN", checks=0)],
        resolve=resolve,
    )


def test_delivery_gate_derives_the_root_and_reds_on_an_unreachable_origin(tmp_path: Path) -> None:
    """From a subdirectory of any checkout it derives that root and fails on a dead origin."""
    repo = scratch_repo(tmp_path)
    completed = run_gate(DELIVERY_GATE, cwd=repo / "nested" / "deeper")
    assert completed.returncode == 1, completed.stdout
    assert "cannot verify delivery state" in completed.stdout, completed.stdout
    assert str(repo.resolve()) in completed.stdout, completed.stdout
    assert "ls-remote" in completed.stdout, completed.stdout


def test_delivery_gate_reds_when_it_cannot_derive_the_root(tmp_path: Path) -> None:
    """Outside every checkout there is no root to verify, which is a failure, not a pass."""
    completed = run_gate(DELIVERY_GATE, cwd=tmp_path)
    assert completed.returncode == 1, completed.stdout
    assert "cannot derive the repo root" in completed.stdout, completed.stdout


def test_delivery_gate_reds_a_mergeable_pr_that_never_ran_ci(tmp_path: Path) -> None:
    """A mergeable open PR with zero check runs is a proven CI hole and sets exit 1."""
    repo = pushed_repo(tmp_path, ["work/hole", "work/live"])
    completed = delivery_gate(repo, [pr(7, head="work/hole", checks=0), pr(8, head="work/live", checks=3)])
    assert completed.returncode == 1, completed.stdout
    assert "NO-CI-MERGEABLE #7" in completed.stdout, completed.stdout


def test_delivery_gate_reports_a_conflicted_pr_without_reding(tmp_path: Path) -> None:
    """A conflicted zero-check PR is reported by name and does not set exit 1."""
    repo = pushed_repo(tmp_path, ["work/snag", "work/live"])
    completed = delivery_gate(
        repo,
        [pr(9, head="work/snag", mergeable="CONFLICTING", checks=0), pr(8, head="work/live")],
    )
    assert completed.returncode == 0, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #9" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_is_quiet_about_a_pr_whose_checks_ran(tmp_path: Path) -> None:
    """Any PR with check runs is in flight, so the gate says nothing about it."""
    repo = pushed_repo(tmp_path, ["work/live"])
    completed = delivery_gate(repo, [pr(3, head="work/live", checks=2)])
    assert completed.returncode == 0, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #" not in completed.stdout, completed.stdout
    assert "CI-UNVERIFIED #" not in completed.stdout, completed.stdout


def test_delivery_gate_ignores_a_pr_whose_head_left_origin(tmp_path: Path) -> None:
    """A head absent from origin is the orphan class, not a CI hole about a pushed branch."""
    repo = pushed_repo(tmp_path, ["work/landed"])
    completed = delivery_gate(repo, [pr(4, head="work/never-pushed", checks=0), pr(5, head="work/landed")])
    assert completed.returncode == 0, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_refuses_an_empty_pr_sweep(tmp_path: Path) -> None:
    """An empty sweep is unverifiable, never a clean zero-hole verdict."""
    repo = pushed_repo(tmp_path, ["work/hole"])
    completed = delivery_gate(repo, [])
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE" not in completed.stdout, completed.stdout


def test_delivery_gate_reports_a_wholly_conflicted_sweep_as_working(tmp_path: Path) -> None:
    """Every open PR conflicted means zero check runs everywhere, and that is a working answer."""
    repo = pushed_repo(tmp_path, ["work/snag", "work/other"])
    completed = delivery_gate(
        repo,
        [
            pr(9, head="work/snag", mergeable="CONFLICTING", checks=0),
            pr(10, head="work/other", mergeable="CONFLICTING", checks=0),
        ],
    )
    assert completed.returncode == 0, completed.stdout
    assert "gh-unavailable" not in completed.stdout, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #9" in completed.stdout, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #10" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_refuses_a_sweep_that_lost_the_ci_field(tmp_path: Path) -> None:
    """A row without statusCheckRollup is a broken projection, told apart from a zero-check PR."""
    repo = pushed_repo(tmp_path, ["work/quiet"])
    bare: dict[str, object] = {
        "number": 11,
        "state": "OPEN",
        "headRefName": "work/quiet",
        "mergeable": "MERGEABLE",
    }
    completed = delivery_gate(repo, [bare])
    assert completed.returncode == 2, completed.stdout
    assert "statusCheckRollup" in completed.stdout, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout


def test_delivery_gate_refuses_a_history_sweep_at_the_item_cap(tmp_path: Path) -> None:
    """A truncated history would turn a merged PR past the cap into a fatal false orphan."""
    repo = pushed_repo(tmp_path, ["work/landed"])
    truncated = [pr(1000 + index, head="work/landed", checks=1) for index in range(1000)]
    completed = delivery_gate(repo, truncated)
    assert completed.returncode == 2, completed.stdout
    assert "1000" in completed.stdout, completed.stdout
    assert "cap" in completed.stdout, completed.stdout
    assert "ORPHAN" not in completed.stdout, completed.stdout


def test_delivery_gate_does_not_call_a_merged_pr_an_orphan(tmp_path: Path) -> None:
    """A merged PR covers its branch whatever the branch list says."""
    repo = pushed_repo(tmp_path, ["work/landed"])
    merged: dict[str, object] = {"number": 12, "state": "MERGED", "headRefName": "work/landed"}
    completed = delivery_gate(repo, [merged], open_prs=[])
    assert completed.returncode == 0, completed.stdout
    assert "ORPHAN" not in completed.stdout, completed.stdout
    assert "0 orphaned" in completed.stdout, completed.stdout


def test_delivery_gate_refuses_two_sweeps_that_disagree_on_open_heads(tmp_path: Path) -> None:
    """The two sweeps are independent derivations; disagreement is truncation, never a pass."""
    repo = pushed_repo(tmp_path, ["work/hole", "work/live"])
    history = [pr(7, head="work/hole", checks=0), pr(8, head="work/live", checks=3)]
    completed = delivery_gate(repo, history, open_prs=[history[0]])
    assert completed.returncode == 2, completed.stdout
    assert "disagree on open heads" in completed.stdout, completed.stdout
    assert "work/live" in completed.stdout, completed.stdout


def test_delivery_gate_counts_open_pull_requests_not_open_branches(tmp_path: Path) -> None:
    """Two open PRs on one branch are two PRs; the summary must not report a set cardinality."""
    repo = pushed_repo(tmp_path, ["work/live"])
    completed = delivery_gate(repo, [pr(21, head="work/live", checks=1), pr(22, head="work/live", checks=1)])
    assert completed.returncode == 0, completed.stdout
    assert "2 open PRs" in completed.stdout, completed.stdout
    assert "1 open PRs" not in completed.stdout, completed.stdout


def test_delivery_gate_names_a_missing_gh(tmp_path: Path) -> None:
    """A gh absent from PATH is named and exits 2, not reported as zero holes."""
    repo = pushed_repo(tmp_path, ["work/hole"])
    completed = delivery_gate(repo, None)
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "gh" in completed.stdout, completed.stdout


def test_delivery_gate_reports_an_unresolved_mergeability(tmp_path: Path) -> None:
    """An UNKNOWN mergeability is reported as unclassified and never reds as a hole."""
    repo = pushed_repo(tmp_path, ["work/hole", "work/live"])
    completed = delivery_gate(
        repo, [pr(6, head="work/hole", mergeable="UNKNOWN", checks=0), pr(2, head="work/live")]
    )
    assert completed.returncode == 0, completed.stdout
    assert "CI-UNVERIFIED #6" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_resolves_a_bulk_unknown_into_the_conflict_class(tmp_path: Path) -> None:
    """The bulk sweep says UNKNOWN until GitHub computes it; one resolve must name the conflict."""
    completed = _resolve_unknown_gate(tmp_path, "CONFLICTING")
    assert completed.returncode == 0, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #9" in completed.stdout, completed.stdout
    assert "CI-UNVERIFIED #" not in completed.stdout, completed.stdout


def test_delivery_gate_refuses_a_failed_mergeability_resolve(
    tmp_path: Path,
) -> None:
    """A resolve that cannot run leaves the PR unclassified, which is unverifiable, not clean."""
    completed = _resolve_unknown_gate(tmp_path, None)
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "pr view" in completed.stdout, completed.stdout
