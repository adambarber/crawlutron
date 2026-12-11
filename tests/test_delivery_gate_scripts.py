"""The delivery gate must fail loudly: a false clean is worse than no gate."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.executables import require_executable
from tests._gate_script_harness import gate_env, run_gate
from tests._host_assert import host_in_text
from tests._subprocess_helpers import run_cmd
from utils.paths import REPO_ROOT

DELIVERY_GATE = REPO_ROOT / "scripts" / "delivery_gate.sh"
_SEED_IDENTITY = ["-c", "user.name=gate", "-c", "user.email=gate@example.invalid"]
_OWNER = ["-c", "user.name=owner", "-c", "user.email=owner@crawlutron.dev"]
_PROBE = ["-c", "user.name=Gate Probe", "-c", "user.email=gate@example.invalid"]


def _scratch_repo(root: Path) -> Path:
    """A git repo whose ``origin`` cannot be reached, one level below ``root``."""
    repo = root / "scratch"
    (repo / "nested" / "deeper").mkdir(parents=True)
    run_cmd([require_executable("git"), "init", "-q", str(repo)], env=gate_env())
    run_cmd(
        [require_executable("git"), "-C", str(repo), "remote", "add", "origin", str(root / "no-such-remote")],
        env=gate_env(),
    )
    return repo


def test_delivery_gate_derives_the_root_and_reds_on_an_unreachable_origin(tmp_path: Path) -> None:
    """From a subdirectory of any checkout it derives that root and fails on a dead origin."""
    repo = _scratch_repo(tmp_path)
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


def _no_gh_path(root: Path) -> str:
    """A PATH holding git and dirname, with no ``gh`` at all."""
    bindir = root / "shims"
    bindir.mkdir()
    for name in ("git", "dirname"):
        (bindir / name).symlink_to(require_executable(name))
    assert shutil.which("gh", path=str(bindir)) is None, "a gh leaked into the shim PATH"
    return str(bindir)


def _two_sweep_shim(
    root: Path,
    history: list[dict[str, object]],
    open_prs: list[dict[str, object]],
    *,
    resolve: str | None = "UNKNOWN",
) -> str:
    """A PATH whose ``gh`` answers the history sweep, the open sweep, and a single resolve."""
    bindir = root / "shims"
    bindir.mkdir(exist_ok=True)
    for name in ("git", "dirname"):
        (bindir / name).symlink_to(require_executable(name))
    (bindir / "history.json").write_text(json.dumps(history))
    (bindir / "open.json").write_text(json.dumps(open_prs))
    (bindir / "view.json").write_text(json.dumps({"mergeable": resolve}))
    gh = bindir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *"pr view"*) [ -s "$(dirname "$0")/view.json" ] && exec '
        f'{require_executable("cat")} "$(dirname "$0")/view.json" ;;\n'
        f'  *statusCheckRollup*) exec {require_executable("cat")} "$(dirname "$0")/open.json" ;;\n'
        f'  *) exec {require_executable("cat")} "$(dirname "$0")/history.json" ;;\n'
        "esac\n"
        "exit 1\n"
    )
    gh.chmod(0o755)
    if resolve is None:
        (bindir / "view.json").write_text("")
    return str(bindir)


def _pushed_repo(
    root: Path,
    branches: list[str],
    *,
    seed: list[str] | None = None,
    ahead: list[str] | None = None,
) -> Path:
    """A checkout whose ``origin`` holds one branch per name in ``branches``.

    ``seed`` is the identity main is committed with; ``ahead`` adds one commit to
    the first branch under that identity, so a census can see a branch commit.
    """
    git = require_executable("git")
    origin = root / "origin.git"
    repo = root / "scratch"
    repo.mkdir()
    run_cmd([git, "init", "-q", "--bare", str(origin)], env=gate_env())
    run_cmd([git, "init", "-q", "-b", "main", str(repo)], env=gate_env())
    identity = _SEED_IDENTITY if seed is None else seed
    run_cmd([git, "-C", str(repo), *identity, "commit", "-q", "--allow-empty", "-m", "seed"], env=gate_env())
    for branch in branches:
        run_cmd([git, "-C", str(repo), "update-ref", f"refs/heads/{branch}", "HEAD"], env=gate_env())
    if ahead is not None:
        run_cmd([git, "-C", str(repo), "checkout", "-q", branches[0]], env=gate_env())
        command = ["-C", str(repo), *ahead, "commit", "-q", "--allow-empty", "-m", "branch work"]
        run_cmd([git, *command], env=gate_env())
    run_cmd([git, "-C", str(repo), "remote", "add", "origin", str(origin)], env=gate_env())
    run_cmd([git, "-C", str(repo), "push", "-q", "origin", "--all"], env=gate_env())
    return repo


def _pr(number: int, *, head: str, mergeable: str = "MERGEABLE", checks: int = 1) -> dict[str, object]:
    """One ``gh pr list --json`` record carrying ``checks`` successful check runs."""
    rollup = [{"__typename": "CheckRun", "conclusion": "SUCCESS"} for _ in range(checks)]
    return {
        "number": number,
        "state": "OPEN",
        "headRefName": head,
        "mergeable": mergeable,
        "statusCheckRollup": rollup,
    }


def _delivery_gate(
    repo: Path,
    payload: list[dict[str, object]] | None,
    *,
    open_prs: list[dict[str, object]] | None = None,
    resolve: str | None = "UNKNOWN",
) -> subprocess.CompletedProcess[str]:
    """Run the delivery gate against a fake gh (none: no gh at all).

    ``payload`` answers the history sweep, ``open_prs`` the open sweep;
    ``resolve`` answers one ``gh pr view --json mergeable`` (``None``: it fails).
    """
    if payload is None:
        return run_gate(DELIVERY_GATE, cwd=repo, PATH=_no_gh_path(repo.parent))
    served = open_prs if open_prs is not None else [pr for pr in payload if pr["state"] == "OPEN"]
    return run_gate(
        DELIVERY_GATE, cwd=repo, PATH=_two_sweep_shim(repo.parent, payload, served, resolve=resolve)
    )


def test_delivery_gate_reds_a_mergeable_pr_that_never_ran_ci(tmp_path: Path) -> None:
    """A mergeable open PR with zero check runs is a proven CI hole and sets exit 1."""
    repo = _pushed_repo(tmp_path, ["work/hole", "work/live"])
    completed = _delivery_gate(repo, [_pr(7, head="work/hole", checks=0), _pr(8, head="work/live", checks=3)])
    assert completed.returncode == 1, completed.stdout
    assert "NO-CI-MERGEABLE #7" in completed.stdout, completed.stdout


def test_delivery_gate_reports_a_conflicted_pr_without_reding(tmp_path: Path) -> None:
    """A conflicted zero-check PR is reported by name and does not set exit 1."""
    repo = _pushed_repo(tmp_path, ["work/snag", "work/live"])
    completed = _delivery_gate(
        repo,
        [_pr(9, head="work/snag", mergeable="CONFLICTING", checks=0), _pr(8, head="work/live")],
    )
    assert completed.returncode == 0, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #9" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_is_quiet_about_a_pr_whose_checks_ran(tmp_path: Path) -> None:
    """Any PR with check runs is in flight, so the gate says nothing about it."""
    repo = _pushed_repo(tmp_path, ["work/live"])
    completed = _delivery_gate(repo, [_pr(3, head="work/live", checks=2)])
    assert completed.returncode == 0, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #" not in completed.stdout, completed.stdout
    assert "CI-UNVERIFIED #" not in completed.stdout, completed.stdout


def test_delivery_gate_ignores_a_pr_whose_head_left_origin(tmp_path: Path) -> None:
    """A head absent from origin is the orphan class, not a CI hole about a pushed branch."""
    repo = _pushed_repo(tmp_path, ["work/landed"])
    completed = _delivery_gate(repo, [_pr(4, head="work/never-pushed", checks=0), _pr(5, head="work/landed")])
    assert completed.returncode == 0, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_refuses_an_empty_pr_sweep(tmp_path: Path) -> None:
    """An empty sweep is unverifiable, never a clean zero-hole verdict."""
    repo = _pushed_repo(tmp_path, ["work/hole"])
    completed = _delivery_gate(repo, [])
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE" not in completed.stdout, completed.stdout


def test_delivery_gate_reports_a_wholly_conflicted_sweep_as_working(tmp_path: Path) -> None:
    """Every open PR conflicted means zero check runs everywhere, and that is a working answer."""
    repo = _pushed_repo(tmp_path, ["work/snag", "work/other"])
    completed = _delivery_gate(
        repo,
        [
            _pr(9, head="work/snag", mergeable="CONFLICTING", checks=0),
            _pr(10, head="work/other", mergeable="CONFLICTING", checks=0),
        ],
    )
    assert completed.returncode == 0, completed.stdout
    assert "gh-unavailable" not in completed.stdout, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #9" in completed.stdout, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #10" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_refuses_a_sweep_that_lost_the_ci_field(tmp_path: Path) -> None:
    """A row without statusCheckRollup is a broken projection, told apart from a zero-check PR."""
    repo = _pushed_repo(tmp_path, ["work/quiet"])
    bare: dict[str, object] = {
        "number": 11,
        "state": "OPEN",
        "headRefName": "work/quiet",
        "mergeable": "MERGEABLE",
    }
    completed = _delivery_gate(repo, [bare])
    assert completed.returncode == 2, completed.stdout
    assert "statusCheckRollup" in completed.stdout, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout


def test_delivery_gate_refuses_a_history_sweep_at_the_item_cap(tmp_path: Path) -> None:
    """A truncated history would turn a merged PR past the cap into a fatal false orphan."""
    repo = _pushed_repo(tmp_path, ["work/landed"])
    truncated = [_pr(1000 + index, head="work/landed", checks=1) for index in range(1000)]
    completed = _delivery_gate(repo, truncated)
    assert completed.returncode == 2, completed.stdout
    assert "1000" in completed.stdout, completed.stdout
    assert "cap" in completed.stdout, completed.stdout
    assert "ORPHAN" not in completed.stdout, completed.stdout


def test_delivery_gate_does_not_call_a_merged_pr_an_orphan(tmp_path: Path) -> None:
    """A merged PR covers its branch whatever the branch list says."""
    repo = _pushed_repo(tmp_path, ["work/landed"])
    merged: dict[str, object] = {"number": 12, "state": "MERGED", "headRefName": "work/landed"}
    completed = _delivery_gate(repo, [merged], open_prs=[])
    assert completed.returncode == 0, completed.stdout
    assert "ORPHAN" not in completed.stdout, completed.stdout
    assert "0 orphaned" in completed.stdout, completed.stdout


def test_delivery_gate_refuses_two_sweeps_that_disagree_on_open_heads(tmp_path: Path) -> None:
    """The two sweeps are independent derivations; disagreement is truncation, never a pass."""
    repo = _pushed_repo(tmp_path, ["work/hole", "work/live"])
    history = [_pr(7, head="work/hole", checks=0), _pr(8, head="work/live", checks=3)]
    completed = _delivery_gate(repo, history, open_prs=[history[0]])
    assert completed.returncode == 2, completed.stdout
    assert "disagree on open heads" in completed.stdout, completed.stdout
    assert "work/live" in completed.stdout, completed.stdout


def test_delivery_gate_counts_open_pull_requests_not_open_branches(tmp_path: Path) -> None:
    """Two open PRs on one branch are two PRs; the summary must not report a set cardinality."""
    repo = _pushed_repo(tmp_path, ["work/live"])
    completed = _delivery_gate(
        repo, [_pr(21, head="work/live", checks=1), _pr(22, head="work/live", checks=1)]
    )
    assert completed.returncode == 0, completed.stdout
    assert "2 open PRs" in completed.stdout, completed.stdout
    assert "1 open PRs" not in completed.stdout, completed.stdout


def test_delivery_gate_names_a_missing_gh(tmp_path: Path) -> None:
    """A gh absent from PATH is named and exits 2, not reported as zero holes."""
    repo = _pushed_repo(tmp_path, ["work/hole"])
    completed = _delivery_gate(repo, None)
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "gh" in completed.stdout, completed.stdout


def test_delivery_gate_reports_an_unresolved_mergeability(tmp_path: Path) -> None:
    """An UNKNOWN mergeability is reported as unclassified and never reds as a hole."""
    repo = _pushed_repo(tmp_path, ["work/hole", "work/live"])
    completed = _delivery_gate(
        repo, [_pr(6, head="work/hole", mergeable="UNKNOWN", checks=0), _pr(2, head="work/live")]
    )
    assert completed.returncode == 0, completed.stdout
    assert "CI-UNVERIFIED #6" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE #" not in completed.stdout, completed.stdout


def test_delivery_gate_resolves_a_bulk_unknown_into_the_conflict_class(tmp_path: Path) -> None:
    """The bulk sweep says UNKNOWN until GitHub computes it; one resolve must name the conflict."""
    repo = _pushed_repo(tmp_path, ["work/snag"])
    completed = _delivery_gate(
        repo,
        [_pr(9, head="work/snag", mergeable="UNKNOWN", checks=0)],
        resolve="CONFLICTING",
    )
    assert completed.returncode == 0, completed.stdout
    assert "CI-BLOCKED-BY-CONFLICT #9" in completed.stdout, completed.stdout
    assert "CI-UNVERIFIED #" not in completed.stdout, completed.stdout


def test_delivery_gate_refuses_a_failed_mergeability_resolve(tmp_path: Path) -> None:
    """A resolve that cannot run leaves the PR unclassified, which is unverifiable, not clean."""
    repo = _pushed_repo(tmp_path, ["work/snag"])
    completed = _delivery_gate(
        repo,
        [_pr(9, head="work/snag", mergeable="UNKNOWN", checks=0)],
        resolve=None,
    )
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "pr view" in completed.stdout, completed.stdout


@pytest.mark.parametrize(
    ("ahead", "expected"),
    [(_PROBE, 1), (_OWNER, 0)],
    ids=["probe-authored", "owner-authored"],
)
def test_delivery_gate_censuses_branch_authors(tmp_path: Path, ahead: list[str], expected: int) -> None:
    """A branch commit outside main's identity is named; the owner's own stays quiet."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER, ahead=ahead)
    completed = _delivery_gate(repo, [_pr(30, head="work/branch")])
    assert completed.returncode == expected, completed.stdout
    assert ("gate@example.invalid" in completed.stdout) is bool(expected), completed.stdout


def _seed_history(repo: Path, identities: list[list[str]], branch: str, *, push: bool = True) -> None:
    """Commit ``identities`` onto main, newest last, then return to ``branch``.

    A setup failure must be loud; returning to the branch matters because the census
    reads ``origin/main..HEAD``, which is empty while HEAD sits on main.
    """
    git = require_executable("git")
    run_cmd([git, "-C", str(repo), "checkout", "-q", "main"], env=gate_env())
    for identity in identities:
        completed = run_cmd(
            [git, "-C", str(repo), *identity, "commit", "-q", "--allow-empty", "-m", "history"],
            env=gate_env(),
        )
        assert completed.returncode == 0, completed.stderr
    if push:
        pushed = run_cmd([git, "-C", str(repo), "push", "-q", "origin", "main"], env=gate_env())
        assert pushed.returncode == 0, pushed.stderr
    back = run_cmd([git, "-C", str(repo), "checkout", "-q", branch], env=gate_env())
    assert back.returncode == 0, back.stderr


_BOT = [
    "-c",
    "user.name=dependabot[bot]",
    "-c",
    "user.email=49699333+dependabot[bot]@users.noreply.github.com",
]
_CI_BOT = [
    "-c",
    "user.name=github-actions[bot]",
    "-c",
    "user.email=41898282+github-actions[bot]@users.noreply.github.com",
]
_RENOVATE = [
    "-c",
    "user.name=renovate",
    "-c",
    "user.email=renovate@whitesourcesoftware.com",
]


def _branch_commit(repo: Path, identity: list[str], branch: str) -> None:
    """One commit on ``branch`` under ``identity``, after main may have moved under it."""
    git = require_executable("git")
    run_cmd([git, "-C", str(repo), "checkout", "-q", branch], env=gate_env())
    completed = run_cmd(
        [git, "-C", str(repo), *identity, "commit", "-q", "--allow-empty", "-m", "branch work"],
        env=gate_env(),
    )
    assert completed.returncode == 0, completed.stderr


def test_delivery_gate_refuses_a_tied_owner_history(tmp_path: Path) -> None:
    """A one-one tie must not resolve by insertion order; the owner is unverifiable."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER)
    _seed_history(repo, [_PROBE], "work/branch")
    _branch_commit(repo, _OWNER, "work/branch")
    completed = _delivery_gate(repo, [_pr(35, head="work/branch")])
    assert completed.returncode != 0, completed.stdout
    assert "delivery-gate: " in completed.stdout, completed.stdout
    assert "owner identity" in completed.stdout, completed.stdout
    assert "0 foreign-authored" not in completed.stdout, completed.stdout


def test_delivery_gate_prefers_the_owner_on_a_clear_majority(tmp_path: Path) -> None:
    """A clear human majority still resolves, and the owner's branch commit stays quiet."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER)
    _seed_history(repo, [_PROBE, _OWNER, _OWNER], "work/branch")
    _branch_commit(repo, _OWNER, "work/branch")
    completed = _delivery_gate(repo, [_pr(36, head="work/branch")])
    assert completed.returncode == 0, completed.stdout
    assert "0 foreign-authored" in completed.stdout, completed.stdout


def test_delivery_gate_does_not_adopt_a_scanless_automation_identity(tmp_path: Path) -> None:
    """Renovate carries no [bot] suffix; dominating main must not make it the owner."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER)
    _seed_history(repo, [_RENOVATE, _RENOVATE, _RENOVATE, _OWNER], "work/branch")
    _branch_commit(repo, _OWNER, "work/branch")
    completed = _delivery_gate(repo, [_pr(37, head="work/branch")])
    assert completed.returncode == 0, completed.stdout
    assert "0 foreign-authored" in completed.stdout, completed.stdout
    assert not host_in_text(completed.stdout, "whitesourcesoftware.com"), completed.stdout


def test_delivery_gate_never_takes_a_service_address_as_owner(tmp_path: Path) -> None:
    """A bot-named address with a [bot]-less local is automation, not the owner."""
    service = ["-c", "user.name=Release", "-c", "user.email=action@github.com"]
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER)
    _seed_history(repo, [service, service, service, _OWNER], "work/branch")
    _branch_commit(repo, _OWNER, "work/branch")
    completed = _delivery_gate(repo, [_pr(38, head="work/branch")])
    assert completed.returncode == 0, completed.stdout
    assert "0 foreign-authored" in completed.stdout, completed.stdout


def test_delivery_gate_keeps_the_owner_identity_when_bots_dominate(tmp_path: Path) -> None:
    """A bot-majority window must not flip the owner; the owner's branch commit stays quiet."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER, ahead=_OWNER)
    _seed_history(repo, [_BOT, _BOT, _BOT, _CI_BOT, _BOT], "work/branch")
    completed = _delivery_gate(repo, [_pr(31, head="work/branch")])
    assert completed.returncode == 0, completed.stdout
    assert "0 foreign-authored" in completed.stdout, completed.stdout
    assert not host_in_text(completed.stdout, "crawlutron.dev"), completed.stdout


def test_delivery_gate_still_names_a_probe_when_bots_dominate(tmp_path: Path) -> None:
    """Bot exclusion narrows the owner, it does not widen it: a probe author is still named."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER, ahead=_PROBE)
    _seed_history(repo, [_BOT, _BOT, _BOT, _CI_BOT, _BOT], "work/branch")
    completed = _delivery_gate(repo, [_pr(32, head="work/branch")])
    assert completed.returncode == 1, completed.stdout
    assert "1 foreign-authored" in completed.stdout, completed.stdout
    assert "gate@example.invalid" in completed.stdout, completed.stdout


def test_delivery_gate_does_not_promote_a_dominant_bot_to_owner(tmp_path: Path) -> None:
    """Excluding bots narrows the owner; a bot-authored branch commit is still foreign."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_OWNER, ahead=_BOT)
    _seed_history(repo, [_BOT, _BOT, _BOT, _BOT, _CI_BOT], "work/branch")
    completed = _delivery_gate(repo, [_pr(34, head="work/branch")])
    assert completed.returncode == 1, completed.stdout
    assert "1 foreign-authored" in completed.stdout, completed.stdout
    named = [
        line.split("\t")[1] for line in completed.stdout.splitlines() if line.lstrip().startswith("AUTHOR")
    ]
    assert named == ["49699333+dependabot[bot]@users.noreply.github.com"], completed.stdout


def test_delivery_gate_refuses_a_history_of_pure_automation(tmp_path: Path) -> None:
    """With every commit a bot there is no owner to derive, which is unverifiable, not clean."""
    repo = _pushed_repo(tmp_path, ["work/branch"], seed=_BOT)
    _seed_history(repo, [_BOT, _CI_BOT, _BOT], "work/branch")
    completed = _delivery_gate(repo, [_pr(33, head="work/branch")])
    assert completed.returncode == 1, completed.stdout
    assert "cannot verify commit authorship" in completed.stdout, completed.stdout
    assert "all automation" in completed.stdout, completed.stdout
