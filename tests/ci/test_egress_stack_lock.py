"""One egress stack at a time, enforced across processes by the fixture's flock (#2285).

The scheduler marker this replaces was inert on pytest 9 + xdist 3, so the pin is a real
file lock: a peer process asking for it gets ``None`` while the stack holder has it.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import sys
import textwrap
from pathlib import Path

import pytest

from scripts.walk_primitives import read_file_text
from tests._release_git import git_env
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

_FAKE_DOCKER = """\
#!{interpreter}
import json
import os
import sys
from pathlib import Path

payload = {{
    "argv": sys.argv[1:],
    "env": {{
        name: os.environ.get(name)
        for name in ("COMPOSE_CACHE_DIR", "COMPOSE_LOGS_DIR", "COMPOSE_HOST_PORT")
    }},
}}
with Path(os.environ["FAKE_DOCKER_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(payload) + "\\n")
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


def _expected_lock_path() -> Path:
    """The shared lock path derived from hermetic git state, independent of ambient GIT_*."""
    command = ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]
    done = run_cmd(command, cwd=REPO_ROOT, check=True, env=git_env())
    return (Path(done.stdout.strip()) / STACK_LOCK_NAME).resolve()


@pytest.mark.parametrize(
    ("env_name", "relative"),
    [
        ("GIT_DIR", "missing-dir"),
        ("GIT_DIR", ".git"),
        ("GIT_COMMON_DIR", ".git"),
        ("GIT_WORK_TREE", "."),
        ("GIT_INDEX_FILE", ".git/index"),
    ],
    ids=[
        "invalid-git-dir",
        "valid-decoy-git-dir",
        "decoy-git-common-dir",
        "git-work-tree",
        "git-index-file",
    ],
)
def test_stack_lock_ignores_hostile_git_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env_name: str, relative: str
) -> None:
    """Kills lock-git-ambient-env-inherited and lock-git-env-partial-strip mutants."""
    decoy = tmp_path / "decoy"
    init = run_cmd(["git", "init", str(decoy)], env=git_env())
    assert init.returncode == 0, init.stderr
    expected = _expected_lock_path()
    hostile = tmp_path / "missing-dir" if relative == "missing-dir" else decoy / relative
    monkeypatch.setenv(env_name, str(hostile))
    assert stack_lock_path().resolve() == expected


def test_git_common_dir_refuses_when_git_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills lock-git-none-handling: an unavailable git raises loudly instead of empty output."""
    args = ["rev-parse", "--path-format=absolute", "--git-common-dir"]
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError) as caught:
        git_common_dir(args)
    assert str(caught.value) == f"git {' '.join(args)} failed in {REPO_ROOT}"


def _install_fake_docker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Install a fake docker executable on PATH that logs one JSON call per invocation."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text(_FAKE_DOCKER.format(interpreter=sys.executable), encoding="utf-8")
    docker.chmod(0o755)
    log_path = tmp_path / "docker-calls.jsonl"
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log_path))
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    return log_path


def test_stack_setup_failure_preserves_error_and_teardown_scratch_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Kills late-env-binding, teardown-env-dropped, teardown-env-repo-root, lock-fd-not-closed
    and docker-down-argv-wrong mutants."""
    from scripts.battery_lock import acquire_exclusive_lock
    from tests.ci import _egress_lock as lock_module
    from tests.ci import test_egress_runtime_proof as proof
    from tests.ci._egress_health import DeadlineDerivationError

    repo = tmp_path / "git-common"
    init = run_cmd(["git", "init", str(repo)], env=git_env())
    assert init.returncode == 0, init.stderr
    monkeypatch.setattr(lock_module, "REPO_ROOT", repo)
    lock_path = stack_lock_path()
    assert lock_path.resolve() == (repo / ".git" / STACK_LOCK_NAME).resolve()
    assert lock_path.resolve().is_relative_to(tmp_path.resolve())
    log_path = _install_fake_docker(monkeypatch, tmp_path)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    monkeypatch.setattr(proof, "REPO_ROOT", tmp_path)

    generator = inspect.unwrap(proof.egress_stack)(tmp_path_factory)
    with pytest.raises(DeadlineDerivationError) as caught:
        next(generator)

    assert str(caught.value) == f"{tmp_path / 'pytest.ini'} declares no timeout"
    lines = read_file_text(log_path).splitlines()
    assert len(lines) == 1, f"expected one docker invocation, got {lines}"
    call = json.loads(lines[0])
    argv = call["argv"]
    project_name = argv[argv.index("-p") + 1]
    assert project_name.startswith("crawlutron-egress-test-")
    suffix = project_name.removeprefix("crawlutron-egress-test-")
    assert len(suffix) == 8 and set(suffix) <= set("0123456789abcdef")
    assert argv == [
        "compose",
        "-p",
        project_name,
        "-f",
        str(REPO_ROOT / "docker-compose.yml"),
        "-f",
        str(REPO_ROOT / "docker-compose.test.yml"),
        "down",
        "-v",
        "--remove-orphans",
    ]
    env = call["env"]
    mount_root = Path(env[COMPOSE_CACHE_DIR_ENV]).parent
    assert Path(env[COMPOSE_LOGS_DIR_ENV]).parent == mount_root
    assert mount_root.resolve().is_relative_to(tmp_path_factory.getbasetemp().resolve())
    assert not mount_root.resolve().is_relative_to(REPO_ROOT.resolve())
    assert env[COMPOSE_CACHE_DIR_ENV] == str(mount_root / "cache")
    assert env[COMPOSE_LOGS_DIR_ENV] == str(mount_root / "logs")
    assert env["COMPOSE_HOST_PORT"] == ""
    assert (mount_root / "cache").is_dir()
    assert (mount_root / "logs").is_dir()
    assert not (proof.DIAGNOSTICS_DIR / project_name).exists()
    reacquired = acquire_exclusive_lock(lock_path, 0)
    assert reacquired is not None
    os.close(reacquired)
