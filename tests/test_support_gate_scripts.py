"""The lane and delivery gates must fail loudly: a false clean is worse than no gate."""

from __future__ import annotations

import json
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


def _ledger(database: Path, records: dict[str, dict[str, object]]) -> Path:
    """A scratch kv store carrying ``records`` under the plugin's ledger namespace."""
    connection = sqlite3.connect(database)
    with connection:
        connection.execute("create table kv (key text primary key, value text not null)")
        connection.executemany(
            "insert into kv (key, value) values (?, ?)",
            [
                (f"{LEDGER}v4/{'a' * 64}/active/{name}", json.dumps(record))
                for name, record in records.items()
            ],
        )
    connection.close()
    return database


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
