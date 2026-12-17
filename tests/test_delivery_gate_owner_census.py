"""The delivery gate's owner census: automation never becomes the owner identity."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests._delivery_gate_harness import (
    BOT,
    BOT_LOCAL,
    CI_BOT,
    OWNER,
    PROBE,
    RENOVATE,
    branch_commit,
    delivery_gate,
    pr,
    pushed_repo,
    seed_history,
)
from tests._host_assert import host_in_text

#: The automation addresses the gate must refuse as owner, pinned here independently of
#: the gate's own set: an equivalence row relates the two, so neither side drifts alone.
DECLARED_BOT_EMAILS = (
    "noreply@github.com",
    "action@github.com",
    "github-actions@github.com",
    "renovate@whitesourcesoftware.com",
)

_HISTORY_MUTANT = "the owner census admitted automation it must exclude"


def _dominance_census(root: Path, identity: list[str]) -> subprocess.CompletedProcess[str]:
    """Run the gate where ``identity`` authored three of main's commits to one owner commit."""
    branch = "work/branch"
    repo = pushed_repo(root, [branch], seed=OWNER)
    seed_history(repo, [identity, identity, identity, OWNER], branch)
    branch_commit(repo, OWNER, branch)
    return delivery_gate(repo, [pr(40, head=branch)])


def _branch_gate(
    tmp_path: Path,
    *,
    seed: list[str] = OWNER,
    ahead: list[str] | None = None,
    history: list[list[str]] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the gate on one branch with optional history before it."""
    repo = pushed_repo(tmp_path, ["work/branch"], seed=seed, ahead=ahead)
    if history is not None:
        seed_history(repo, history, "work/branch")
    return delivery_gate(repo, [pr(31, head="work/branch")])


def _assert_quiet_owner(completed: subprocess.CompletedProcess[str]) -> None:
    """Assert the sweep found no foreign-authored commit."""
    assert completed.returncode == 0, _HISTORY_MUTANT + f": {completed.stdout}"
    assert "0 foreign-authored" in completed.stdout, completed.stdout


def _dominance_clean(tmp_path: Path, identity: list[str]) -> subprocess.CompletedProcess[str]:
    """Run the dominance census and assert automation stayed excluded."""
    completed = _dominance_census(tmp_path, identity)
    _assert_quiet_owner(completed)
    return completed


def test_delivery_gate_censuses_branch_authors_probe(tmp_path: Path) -> None:
    """A branch commit outside main's identity is named (the mutant: a census that never reads authors)."""
    repo = pushed_repo(tmp_path, ["work/branch"], seed=OWNER, ahead=PROBE)
    completed = delivery_gate(repo, [pr(30, head="work/branch")])
    assert completed.returncode == 1, _HISTORY_MUTANT + f": {completed.stdout}"
    assert "gate@example.invalid" in completed.stdout, completed.stdout


def test_delivery_gate_censuses_branch_authors_owner(tmp_path: Path) -> None:
    """The owner's own branch commit stays quiet (the mutant: a census that names everyone)."""
    completed = _branch_gate(tmp_path, ahead=OWNER)
    _assert_quiet_owner(completed)
    assert "gate@example.invalid" not in completed.stdout, completed.stdout


def test_delivery_gate_refuses_a_tied_owner_history(tmp_path: Path) -> None:
    """A one-one tie must not resolve by insertion order; the owner is unverifiable."""
    repo = pushed_repo(tmp_path, ["work/branch"], seed=OWNER)
    seed_history(repo, [PROBE], "work/branch")
    branch_commit(repo, OWNER, "work/branch")
    completed = delivery_gate(repo, [pr(35, head="work/branch")])
    assert completed.returncode != 0, completed.stdout
    assert "delivery-gate: " in completed.stdout, completed.stdout
    assert "owner identity" in completed.stdout, completed.stdout
    assert "0 foreign-authored" not in completed.stdout, completed.stdout


def test_delivery_gate_prefers_the_owner_on_a_clear_majority(tmp_path: Path) -> None:
    """A clear human majority still resolves, and the owner's branch commit stays quiet."""
    repo = pushed_repo(tmp_path, ["work/branch"], seed=OWNER)
    seed_history(repo, [PROBE, OWNER, OWNER], "work/branch")
    branch_commit(repo, OWNER, "work/branch")
    completed = delivery_gate(repo, [pr(36, head="work/branch")])
    assert completed.returncode == 0, _HISTORY_MUTANT + f": {completed.stdout}"
    assert "0 foreign-authored" in completed.stdout, completed.stdout


def test_delivery_gate_does_not_adopt_a_scanless_automation_identity(tmp_path: Path) -> None:
    """Renovate carries no [bot] suffix; dominating main must not make it the owner."""
    completed = _dominance_clean(tmp_path, RENOVATE)
    assert not host_in_text(completed.stdout, "whitesourcesoftware.com"), completed.stdout


def test_delivery_gate_never_takes_a_service_address_as_owner(tmp_path: Path) -> None:
    """A bot-named address with a [bot]-less local is automation, not the owner."""
    service = ["-c", "user.name=Release", "-c", "user.email=action@github.com"]
    completed = _dominance_census(tmp_path, service)
    assert completed.returncode == 0, _HISTORY_MUTANT + f": {completed.stdout}"
    assert "0 foreign-authored" in completed.stdout, completed.stdout


def test_delivery_gate_keeps_the_owner_identity_when_bots_dominate(tmp_path: Path) -> None:
    """A bot-majority window must not flip the owner; the owner's branch commit stays quiet."""
    completed = _branch_gate(tmp_path, ahead=OWNER, history=[BOT, BOT, BOT, CI_BOT, BOT])
    _assert_quiet_owner(completed)
    assert not host_in_text(completed.stdout, "crawlutron.dev"), completed.stdout


def test_delivery_gate_still_names_a_probe_when_bots_dominate(tmp_path: Path) -> None:
    """Bot exclusion narrows the owner, it does not widen it: a probe author is still named."""
    repo = pushed_repo(tmp_path, ["work/branch"], seed=OWNER, ahead=PROBE)
    seed_history(repo, [BOT, BOT, BOT, CI_BOT, BOT], "work/branch")
    completed = delivery_gate(repo, [pr(32, head="work/branch")])
    assert completed.returncode == 1, _HISTORY_MUTANT + f": {completed.stdout}"
    assert "1 foreign-authored" in completed.stdout, completed.stdout
    assert "gate@example.invalid" in completed.stdout, completed.stdout


def test_delivery_gate_does_not_promote_a_dominant_bot_to_owner(tmp_path: Path) -> None:
    """Excluding bots narrows the owner; a bot-authored branch commit is still foreign."""
    repo = pushed_repo(tmp_path, ["work/branch"], seed=OWNER, ahead=BOT)
    seed_history(repo, [BOT, BOT, BOT, BOT, CI_BOT], "work/branch")
    completed = delivery_gate(repo, [pr(34, head="work/branch")])
    assert completed.returncode == 1, _HISTORY_MUTANT + f": {completed.stdout}"
    assert "1 foreign-authored" in completed.stdout, completed.stdout
    named = [
        line.split("\t")[1] for line in completed.stdout.splitlines() if line.lstrip().startswith("AUTHOR")
    ]
    assert named == ["49699333+dependabot[bot]@users.noreply.github.com"], completed.stdout


@pytest.mark.parametrize("name", ["x[bot]", "X[BOT]", "  x[bot]  "], ids=["lower", "mixed-case", "padded"])
def test_delivery_gate_excludes_a_bot_named_author(tmp_path: Path, name: str) -> None:
    """A [bot] NAME alone marks automation, whatever its address says.

    Mutant: delete the name clause of ``is_bot`` and this row adopts the address.
    """
    identity = ["-c", f"user.name={name}", "-c", "user.email=support@github.com"]
    completed = _dominance_clean(tmp_path, identity)
    assert not host_in_text(completed.stdout, "github.com"), completed.stdout


def test_delivery_gate_keeps_a_human_named_owner_over_a_bot_local_part(tmp_path: Path) -> None:
    """A human name over a [bot] local part is automation: the owner must stay the human.

    Mutant: delete the local-part clause of ``is_bot`` and this row reds with the
    dependabot address adopted as owner.
    """
    completed = _dominance_clean(tmp_path, BOT_LOCAL)
    assert not host_in_text(completed.stdout, "github.com"), completed.stdout


@pytest.mark.parametrize("email", DECLARED_BOT_EMAILS, ids=DECLARED_BOT_EMAILS)
def test_delivery_gate_excludes_every_declared_automation_from_the_owner(tmp_path: Path, email: str) -> None:
    """Each declared automation address, dominating main, never wins the census.

    Mutant: deleting that address from ``_BOT_EMAILS`` makes it the owner and reds only its row.
    """
    completed = _dominance_census(tmp_path, ["-c", "user.name=Service Account", "-c", f"user.email={email}"])
    assert completed.returncode == 0, _HISTORY_MUTANT + f" ({email}): {completed.stdout}"
    assert "0 foreign-authored" in completed.stdout, completed.stdout


def test_the_declared_bot_email_roster_equals_the_gate_set() -> None:
    """The pinned roster and the gate's own set are one fact with two derivations."""
    from tests._delivery_gate_harness import bot_emails

    assert bot_emails() == set(DECLARED_BOT_EMAILS)


def test_delivery_gate_refuses_a_history_of_pure_automation(tmp_path: Path) -> None:
    """With every commit a bot there is no owner to derive, which is unverifiable, not clean."""
    repo = pushed_repo(tmp_path, ["work/branch"], seed=BOT)
    seed_history(repo, [BOT, CI_BOT, BOT], "work/branch")
    completed = delivery_gate(repo, [pr(33, head="work/branch")])
    assert completed.returncode == 1, completed.stdout
    assert "cannot verify commit authorship" in completed.stdout, completed.stdout
    assert "all automation" in completed.stdout, completed.stdout
