"""One egress stack at a time, enforced across processes by the fixture's flock (#2285).

The scheduler marker this replaces was inert on pytest 9 + xdist 3, so the pin is a real
file lock: a peer process asking for it gets ``None`` while the stack holder has it.
"""

from __future__ import annotations

import ast
import inspect
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.ci._egress_lock import STACK_LOCK_NAME, git_common_dir, stack_lock_path
from tests.ci._egress_mounts import COMPOSE_CACHE_DIR_ENV, COMPOSE_LOGS_DIR_ENV

_HOLDER = """\
import sys
from pathlib import Path

from scripts.battery_lock import acquire_exclusive_lock
from tests._subprocess_helpers import run_cmd

lock = Path(sys.argv[1])
print("held" if acquire_exclusive_lock(lock, 0) is not None else "none")
print(run_cmd([sys.executable, sys.argv[2], str(lock)]).stdout.strip())
"""

_PEER = """\
import sys
from pathlib import Path

from scripts.battery_lock import acquire_exclusive_lock

print(acquire_exclusive_lock(Path(sys.argv[1]), 0))
"""


def _child_env() -> dict[str, str]:
    """The environment a child interpreter needs to import this repo's own packages."""
    return {**os.environ, "PYTHONPATH": f"{REPO_ROOT}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"}


def _run_program(program: Path, *arguments: Path) -> list[str]:
    """Run one program in its own process and read back the lines it printed."""
    done = run_cmd(
        [sys.executable, str(program), *(str(argument) for argument in arguments)],
        cwd=REPO_ROOT,
        env=_child_env(),
    )
    assert done.returncode == 0, done.stderr
    return [line for line in done.stdout.splitlines() if line.strip()]


def test_a_second_process_cannot_take_the_stack_lock(tmp_path: Path) -> None:
    """Killer mutant: a lock that is a flag rather than a flock reds this row (peer prints an int)."""
    holder = tmp_path / "holder.py"
    peer = tmp_path / "peer.py"
    holder.write_text(_HOLDER, encoding="utf-8")
    peer.write_text(_PEER, encoding="utf-8")
    lock = tmp_path / "egress-stack.lock"

    while_held = _run_program(holder, lock, peer)
    after_release = _run_program(peer, lock)

    assert while_held == ["held", "None"], f"the peer was not refused while the holder held: {while_held}"
    assert after_release[0].isdigit(), f"the released lock was not acquireable again: {after_release}"


def _fixture_source() -> str:
    """The ``egress_stack`` fixture's own source, dedented so ``ast.parse`` reads it as a module."""
    from tests.ci import test_egress_runtime_proof as proof

    return textwrap.dedent(inspect.getsource(proof.egress_stack))


def test_the_stack_fixture_cannot_build_before_taking_the_lock() -> None:
    """Killer mutant: a fixture that builds first reds this row (two stacks, one machine)."""
    body = _fixture_source()

    lock_at = body.index("acquire_exclusive_lock(")
    build_at = body.index('"build"')
    assert lock_at < build_at, "docker compose build runs before the fixture holds the stack lock"


def test_the_stack_fixture_locks_the_shared_common_dir_path() -> None:
    """Killer mutant: a fixture lock under tmp_path reds this row (two runs lock two files)."""
    tree = ast.parse(_fixture_source())
    bound = {
        ast.unparse(target): ast.unparse(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
    }
    passed = [
        ast.unparse(node.args[0])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "battery_lock.acquire_exclusive_lock"
    ]

    assert len(passed) == 1, f"the fixture must take the stack lock once, took it via {passed}"
    assert bound.get(passed[0]) == "stack_lock_path()", (
        f"the fixture locks {passed[0]} = {bound.get(passed[0])!r}, not the shared stack_lock_path()"
    )


def test_every_worker_and_worktree_resolves_one_lock_path() -> None:
    """Killer mutant: a lock under a worker's tmp dir reds this row (one lock per worker)."""
    path = stack_lock_path()

    assert path.is_absolute()
    assert path == stack_lock_path()
    assert path.parent == Path(git_common_dir(["rev-parse", "--path-format=absolute", "--git-common-dir"]))
    assert path.name == STACK_LOCK_NAME


def test_stack_setup_failure_preserves_error_and_teardown_scratch_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills late-env-binding mutants: setup failure keeps its own error and teardown has scratch env."""
    from tests.ci import test_egress_runtime_proof as proof
    from tests.ci._egress_health import DeadlineDerivationError

    mount_root = tmp_path / "egress-bind-mounts"

    class _Factory:
        def mktemp(self, name: str) -> Path:
            assert name == "egress-bind-mounts"
            return mount_root

    def fail_setup() -> float:
        raise DeadlineDerivationError("original setup failure")

    calls: list[tuple[str, list[str], dict[str, str] | None]] = []

    def fake_docker(project_name: str, cmd: list[str], **kwargs: object):
        env = kwargs.get("env")
        typed_env = env if isinstance(env, dict) else None
        calls.append((project_name, cmd, typed_env))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(proof, "stack_lock_path", lambda: tmp_path / "stack.lock")
    monkeypatch.setattr(proof, "setup_deadline_seconds", fail_setup)
    monkeypatch.setattr(proof, "_docker_compose", fake_docker)
    generator = inspect.unwrap(proof.egress_stack)(_Factory())
    with pytest.raises(DeadlineDerivationError) as caught:
        next(generator)

    assert str(caught.value) == "original setup failure"
    assert len(calls) == 1
    _, cmd, env = calls[0]
    assert cmd == ["down", "-v", "--remove-orphans"]
    assert env is not None
    assert env[COMPOSE_CACHE_DIR_ENV] == str(mount_root / "cache")
    assert env[COMPOSE_LOGS_DIR_ENV] == str(mount_root / "logs")
