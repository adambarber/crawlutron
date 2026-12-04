"""The lane and delivery gates must fail loudly: a false clean is worse than no gate."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

from scripts.executables import BASH, require_executable
from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd
from utils.paths import REPO_ROOT

#: The dynamic-task plugin's ledger namespace, as the host spells it into the kv store.
LEDGER = "plugin:" + "dynamic-task".encode("utf-16-be").hex() + ":ledger/"

LANE_GATE = REPO_ROOT / "scripts" / "lane_gate.sh"
DELIVERY_GATE = REPO_ROOT / "scripts" / "delivery_gate.sh"


def _env(**overrides: str) -> dict[str, str]:
    """A hermetic environment: no inherited git state, no ambient gate override."""
    environment = git_env(**overrides)
    environment.setdefault("HOME", str(Path.home()))
    for name in ("REPO", "OPENCODE_DB", "LANE_TARGET", "OPENCODE_STATE_DIR"):
        environment.pop(name, None)
    environment.update(overrides)
    return environment


def _run_gate(script: Path, *, cwd: Path, **overrides: str) -> subprocess.CompletedProcess[str]:
    """Run one gate script from ``cwd`` and return its completed process."""
    return run_cmd([require_executable(BASH), str(script)], cwd=cwd, env=_env(**overrides))


def _store(database: Path, entries: dict[str, dict[str, object]]) -> Path:
    """A scratch kv store carrying each key suffix under the plugin's ledger namespace."""
    connection = sqlite3.connect(database)
    with connection:
        connection.execute("create table kv (key text primary key, value text not null)")
        connection.executemany(
            "insert into kv (key, value) values (?, ?)",
            [(f"{LEDGER}{suffix}", json.dumps(record)) for suffix, record in entries.items()],
        )
    connection.close()
    return database


def _ledger(database: Path, records: dict[str, dict[str, object]]) -> Path:
    """A scratch kv store whose records are all active tasks."""
    return _store(
        database,
        {f"v4/{'a' * 64}/active/{name}": record for name, record in records.items()},
    )


def _lane_gate(database: Path) -> subprocess.CompletedProcess[str]:
    """Run the lane gate against a scratch store, expecting eight free slots."""
    return _run_gate(LANE_GATE, cwd=REPO_ROOT, OPENCODE_DB=str(database), LANE_TARGET="8")


def test_lane_gate_names_a_renamed_lifecycle_column(tmp_path: Path) -> None:
    """A store renamed ``state`` to ``status`` must red naming both, not report zero agents."""
    database = _ledger(
        tmp_path / "opencode.db",
        {f"ses_{index}": {"status": "active", "agentLabel": f"agent-{index}"} for index in range(8)},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "FAILED" in completed.stdout, completed.stdout
    assert "'state'" in completed.stdout, completed.stdout
    assert "status" in completed.stdout, completed.stdout
    assert "0/8" not in completed.stdout, completed.stdout


def test_lane_gate_counts_active_agents_once_the_schema_matches(tmp_path: Path) -> None:
    """Eight active records on the expected schema read as ``8/8 active`` and pass."""
    database = _ledger(
        tmp_path / "opencode.db",
        {f"ses_{index}": {"state": "active", "agentLabel": f"agent-{index}"} for index in range(8)},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 0, completed.stdout
    assert "8/8 active" in completed.stdout, completed.stdout
    assert "schema verified: kv[key, value]" in completed.stdout, completed.stdout


def test_lane_gate_reports_zero_active_only_from_a_verified_schema(tmp_path: Path) -> None:
    """Zero rows is a free-slot verdict only after the schema was verified, and says so."""
    database = _ledger(tmp_path / "opencode.db", {})
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "0/8 active" in completed.stdout, completed.stdout
    assert "schema verified: kv[key, value]" in completed.stdout, completed.stdout
    assert "0 ledger rows" in completed.stdout, completed.stdout


def test_lane_gate_reads_a_delivered_only_store_as_idle_not_broken(tmp_path: Path) -> None:
    """Delivered tokens are not tasks: an idle store reports idle, never a schema fault."""
    suffix = f"delivered/ses_delivered/{'b' * 64}"
    database = _store(
        tmp_path / "opencode.db",
        {f"v3/{suffix}": {"at": 1, "token": "t"}, f"v4/{'a' * 64}/{suffix}": {"at": 2, "token": "u"}},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "0/8 active" in completed.stdout, completed.stdout
    assert "schema verified: kv[key, value]" in completed.stdout, completed.stdout
    assert "FAILED" not in completed.stdout, completed.stdout
    assert "2 ledger rows" in completed.stdout, completed.stdout


def test_lane_gate_counts_active_tasks_alongside_delivered_records(tmp_path: Path) -> None:
    """Delivered rows are skipped while the three real active tasks are counted."""
    delivered: dict[str, dict[str, object]] = {
        f"v3/delivered/ses_{i}/{i:064d}": {"at": i, "token": "t"} for i in range(5)
    }
    active: dict[str, dict[str, object]] = {
        f"v4/{'a' * 64}/active/ses_{i}": {"state": "active", "agentLabel": f"a{i}"} for i in range(3)
    }
    completed = _lane_gate(_store(tmp_path / "opencode.db", {**delivered, **active}))
    assert "3/8 active" in completed.stdout, completed.stdout
    assert "FAILED" not in completed.stdout, completed.stdout


def test_lane_gate_names_the_kind_of_a_stateless_non_delivered_record(tmp_path: Path) -> None:
    """A renamed column reds naming the record kind and its actual columns."""
    database = _store(
        tmp_path / "opencode.db",
        {f"v4/{'a' * 64}/retained/ses_x": {"status": "active", "agentLabel": "x"}},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "FAILED" in completed.stdout, completed.stdout
    assert "'retained'" in completed.stdout, completed.stdout
    assert "status" in completed.stdout, completed.stdout
    assert "is not an active task" in completed.stdout, completed.stdout
    assert "expected the 'state' column" not in completed.stdout, completed.stdout


def test_lane_gate_reds_a_state_two_near_miss(tmp_path: Path) -> None:
    """``state_two`` is not a lifecycle column, so it must red rather than read as idle."""
    database = _store(
        tmp_path / "opencode.db",
        {f"v4/{'a' * 64}/active/ses_x": {"state_two": "active", "agentLabel": "x"}},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "FAILED" in completed.stdout, completed.stdout
    assert "state_two" in completed.stdout, completed.stdout


def test_lane_gate_counts_uppercase_state_values_as_active(tmp_path: Path) -> None:
    """An enum spelling change to ``ACTIVE`` still reads as an active agent."""
    database = _ledger(
        tmp_path / "opencode.db",
        {f"ses_{i}": {"state": "ACTIVE", "agentLabel": f"a{i}"} for i in range(8)},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 0, completed.stdout
    assert "8/8 active" in completed.stdout, completed.stdout


def test_lane_gate_does_not_read_state_in_a_non_terminal_segment(tmp_path: Path) -> None:
    """A key segment spelled ``state`` is not a lifecycle kind, so it never counts active."""
    database = _store(
        tmp_path / "opencode.db",
        {f"v4/{'a' * 64}/state/ses_x": {"state": "active", "agentLabel": "x"}},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "FAILED" in completed.stdout, completed.stdout
    assert "is not an active task" in completed.stdout, completed.stdout
    assert "0/8 active" not in completed.stdout, completed.stdout
    assert "1/8 active" not in completed.stdout, completed.stdout


def test_lane_gate_names_a_missing_ledger_table(tmp_path: Path) -> None:
    """A store without the kv table is unreadable, not empty."""
    database = tmp_path / "opencode.db"
    connection = sqlite3.connect(database)
    with connection:
        connection.execute("create table event (id integer primary key)")
    connection.close()
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "'kv'" in completed.stdout, completed.stdout
    assert "missing" in completed.stdout, completed.stdout


def test_lane_gate_classifies_a_short_non_hex_id_segment(tmp_path: Path) -> None:
    """A v4 key whose id segment is short and non-hex names its kind, never the id."""
    database = _store(
        tmp_path / "opencode.db",
        {"v4/ses_ab12/active/ses_x": {"state": "active", "agentLabel": "x"}},
    )
    completed = _lane_gate(database)
    assert "1/8 active" in completed.stdout, completed.stdout
    assert "FAILED" not in completed.stdout, completed.stdout


def test_lane_gate_classifies_an_id_segment_carrying_separators(tmp_path: Path) -> None:
    """An id segment holding ``-`` or ``_`` is still not mistaken for the record kind."""
    database = _store(
        tmp_path / "opencode.db",
        {"v4/run-42_a/active/ses_x": {"state": "active", "agentLabel": "x"}},
    )
    completed = _lane_gate(database)
    assert "1/8 active" in completed.stdout, completed.stdout
    assert "FAILED" not in completed.stdout, completed.stdout


def test_lane_gate_reds_a_genuinely_unknown_kind(tmp_path: Path) -> None:
    """A kind outside the gate's vocabulary is a schema fault and must be named as one."""
    database = _store(
        tmp_path / "opencode.db",
        {f"v4/{'a' * 64}/queued/ses_x": {"state": "queued", "agentLabel": "x"}},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "unrecognised record kind 'queued'" in completed.stdout, completed.stdout


def test_lane_gate_ignores_a_unicode_digit_version_segment(tmp_path: Path) -> None:
    """Non-ASCII digits do not make a version segment, so the first segment is the kind slot."""
    database = _store(
        tmp_path / "opencode.db",
        {f"v\u0664/{'a' * 64}/queued/ses_x": {"state": "queued", "agentLabel": "x"}},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "unrecognised record kind 'v\u0664'" in completed.stdout, completed.stdout
    assert "record kind 'queued'" not in completed.stdout, completed.stdout


def test_lane_gate_names_a_key_with_no_kind_segment(tmp_path: Path) -> None:
    """A key too short to hold a kind is reported by the label that says exactly that."""
    database = _store(tmp_path / "opencode.db", {"v4/ses_x": {"state": "active"}})
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "unrecognised record kind '<no kind segment>'" in completed.stdout, completed.stdout


def test_lane_gate_names_an_active_task_that_carries_no_label(tmp_path: Path) -> None:
    """An unlabelled active record reads by a named placeholder, never a bare ``?``."""
    database = _store(
        tmp_path / "opencode.db",
        {f"v4/{'a' * 64}/active/ses_x": {"state": "active"}},
    )
    completed = _lane_gate(database)
    assert completed.returncode == 1, completed.stdout
    assert "FREE SLOTS — <unlabelled active task>" in completed.stdout, completed.stdout
    assert "none active" not in completed.stdout, completed.stdout


def _scratch_repo(root: Path) -> Path:
    """A git repo whose ``origin`` cannot be reached, one level below ``root``."""
    repo = root / "scratch"
    (repo / "nested" / "deeper").mkdir(parents=True)
    run_cmd([require_executable("git"), "init", "-q", str(repo)], env=_env())
    run_cmd(
        [require_executable("git"), "-C", str(repo), "remote", "add", "origin", str(root / "no-such-remote")],
        env=_env(),
    )
    return repo


def test_delivery_gate_derives_the_root_and_reds_on_an_unreachable_origin(tmp_path: Path) -> None:
    """From a subdirectory of any checkout it derives that root and fails on a dead origin."""
    repo = _scratch_repo(tmp_path)
    completed = _run_gate(DELIVERY_GATE, cwd=repo / "nested" / "deeper")
    assert completed.returncode == 1, completed.stdout
    assert "cannot verify delivery state" in completed.stdout, completed.stdout
    assert str(repo.resolve()) in completed.stdout, completed.stdout
    assert "ls-remote" in completed.stdout, completed.stdout


def test_delivery_gate_reds_when_it_cannot_derive_the_root(tmp_path: Path) -> None:
    """Outside every checkout there is no root to verify, which is a failure, not a pass."""
    completed = _run_gate(DELIVERY_GATE, cwd=tmp_path)
    assert completed.returncode == 1, completed.stdout
    assert "cannot derive the repo root" in completed.stdout, completed.stdout


def _shim_path(root: Path, payload: list[dict[str, object]] | None) -> str:
    """A PATH holding only git, dirname, and a ``gh`` that prints ``payload``."""
    bindir = root / "shims"
    bindir.mkdir()
    for name in ("git", "dirname"):
        (bindir / name).symlink_to(require_executable(name))
    if payload is None:
        assert shutil.which("gh", path=str(bindir)) is None, "a gh leaked into the shim PATH"
        return str(bindir)
    served = bindir / "gh-payload.json"
    served.write_text(json.dumps(payload))
    gh = bindir / "gh"
    gh.write_text(f"#!/bin/sh\nexec {require_executable('cat')} {served}\n")
    gh.chmod(0o755)
    return str(bindir)


def _pushed_repo(root: Path, branches: list[str]) -> Path:
    """A checkout whose ``origin`` holds one branch per name in ``branches``."""
    git = require_executable("git")
    origin = root / "origin.git"
    repo = root / "scratch"
    repo.mkdir()
    run_cmd([git, "init", "-q", "--bare", str(origin)], env=_env())
    run_cmd([git, "init", "-q", "-b", "main", str(repo)], env=_env())
    identity = ["-c", "user.name=gate", "-c", "user.email=gate@example.invalid"]
    seed = ["-C", str(repo), *identity, "commit", "-q", "--allow-empty", "-m", "seed"]
    run_cmd([git, *seed], env=_env())
    for branch in branches:
        run_cmd([git, "-C", str(repo), "update-ref", f"refs/heads/{branch}", "HEAD"], env=_env())
    run_cmd([git, "-C", str(repo), "remote", "add", "origin", str(origin)], env=_env())
    run_cmd([git, "-C", str(repo), "push", "-q", "origin", "--all"], env=_env())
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


def _delivery_gate(repo: Path, payload: list[dict[str, object]] | None) -> subprocess.CompletedProcess[str]:
    """Run the delivery gate against a fake gh serving ``payload`` (none: no gh at all)."""
    return _run_gate(DELIVERY_GATE, cwd=repo, PATH=_shim_path(repo.parent, payload))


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


def test_delivery_gate_refuses_a_sweep_holding_no_check_runs(tmp_path: Path) -> None:
    """With zero check runs anywhere the probe cannot prove it reads checks: exit 2."""
    repo = _pushed_repo(tmp_path, ["work/hole", "work/snag"])
    completed = _delivery_gate(
        repo,
        [
            _pr(7, head="work/hole", checks=0),
            _pr(9, head="work/snag", mergeable="CONFLICTING", checks=0),
        ],
    )
    assert completed.returncode == 2, completed.stdout
    assert "gh-unavailable" in completed.stdout, completed.stdout
    assert "NO-CI-MERGEABLE" not in completed.stdout, completed.stdout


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
