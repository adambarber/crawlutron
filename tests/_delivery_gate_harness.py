"""Shared rig for the delivery gate tests: scratch repositories, gh shims, and gate runs."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path

from scripts.executables import require_executable
from scripts.walk_primitives import read_file_text
from tests._gate_script_harness import gate_env, run_gate
from tests._subprocess_helpers import run_cmd
from utils.paths import REPO_ROOT

DELIVERY_GATE = REPO_ROOT / "scripts" / "delivery_gate.sh"
SEED_IDENTITY = ["-c", "user.name=gate", "-c", "user.email=gate@example.invalid"]
OWNER = ["-c", "user.name=owner", "-c", "user.email=owner@crawlutron.dev"]
PROBE = ["-c", "user.name=Gate Probe", "-c", "user.email=gate@example.invalid"]
BOT = [
    "-c",
    "user.name=dependabot[bot]",
    "-c",
    "user.email=49699333+dependabot[bot]@users.noreply.github.com",
]
CI_BOT = [
    "-c",
    "user.name=github-actions[bot]",
    "-c",
    "user.email=41898282+github-actions[bot]@users.noreply.github.com",
]
RENOVATE = [
    "-c",
    "user.name=renovate",
    "-c",
    "user.email=renovate@whitesourcesoftware.com",
]
# A human name over a [bot] local part: only the address's local part marks it automation.
BOT_LOCAL = [
    "-c",
    "user.name=Adam Owner",
    "-c",
    "user.email=49699333+dependabot[bot]@users.noreply.github.com",
]


def scratch_repo(root: Path) -> Path:
    """A git repo whose ``origin`` cannot be reached, one level below ``root``."""
    repo = root / "scratch"
    (repo / "nested" / "deeper").mkdir(parents=True)
    run_cmd([require_executable("git"), "init", "-q", str(repo)], env=gate_env())
    run_cmd(
        [require_executable("git"), "-C", str(repo), "remote", "add", "origin", str(root / "no-such-remote")],
        env=gate_env(),
    )
    return repo


def no_gh_path(root: Path) -> str:
    """A PATH holding git and dirname, with no ``gh`` at all."""
    bindir = root / "shims"
    bindir.mkdir()
    for name in ("git", "dirname"):
        (bindir / name).symlink_to(require_executable(name))
    assert shutil.which("gh", path=str(bindir)) is None, "a gh leaked into the shim PATH"
    return str(bindir)


def two_sweep_shim(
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


def pushed_repo(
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
    identity = SEED_IDENTITY if seed is None else seed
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


def pr(number: int, *, head: str, mergeable: str = "MERGEABLE", checks: int = 1) -> dict[str, object]:
    """One ``gh pr list --json`` record carrying ``checks`` successful check runs."""
    rollup = [{"__typename": "CheckRun", "conclusion": "SUCCESS"} for _ in range(checks)]
    return {
        "number": number,
        "state": "OPEN",
        "headRefName": head,
        "mergeable": mergeable,
        "statusCheckRollup": rollup,
    }


def delivery_gate(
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
        return run_gate(DELIVERY_GATE, cwd=repo, PATH=no_gh_path(repo.parent))
    served = open_prs if open_prs is not None else [row for row in payload if row["state"] == "OPEN"]
    shim = two_sweep_shim(repo.parent, payload, served, resolve=resolve)
    return run_gate(DELIVERY_GATE, cwd=repo, PATH=shim)


def seed_history(repo: Path, identities: list[list[str]], branch: str, *, push: bool = True) -> None:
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


def branch_commit(repo: Path, identity: list[str], branch: str) -> None:
    """One commit on ``branch`` under ``identity``, after main may have moved under it."""
    git = require_executable("git")
    run_cmd([git, "-C", str(repo), "checkout", "-q", branch], env=gate_env())
    completed = run_cmd(
        [git, "-C", str(repo), *identity, "commit", "-q", "--allow-empty", "-m", "branch work"],
        env=gate_env(),
    )
    assert completed.returncode == 0, completed.stderr


def bot_emails() -> set[str]:
    """The automation addresses the delivery gate's own embedded program declares."""
    source = read_file_text(DELIVERY_GATE)
    marker = "<<'PYEOF'\n"
    assert marker in source, "the delivery gate has no embedded program heredoc"
    body = source.split(marker, 1)[1]
    assert "\nPYEOF" in body, "the embedded program heredoc is never closed"
    for node in ast.walk(ast.parse(body.split("\nPYEOF", 1)[0])):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "_BOT_EMAILS" for target in node.targets):
            continue
        assert node.value.args, "the _BOT_EMAILS frozenset carries no argument"
        values = ast.literal_eval(node.value.args[0])
        assert isinstance(values, (set, frozenset, list, tuple)), values
        return {str(item) for item in values}
    raise AssertionError("the delivery gate declares no _BOT_EMAILS")
