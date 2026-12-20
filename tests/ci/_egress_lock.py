"""One egress stack at a time: the lock path, the wait, and the refusal that names the holder.

The pin lives at the resource the rows share, so it holds across workers and across worktrees
on the same machine; a scheduler group marker does not on pytest 9 + xdist 3 (#2285).
"""

from __future__ import annotations

from pathlib import Path

from scripts import battery_lock
from tests.chokepoint_paths import REPO_ROOT
from utils.git import run_git

STACK_LOCK_NAME = "egress-stack.lock"
# Seconds a row waits for a peer's stack: the 120s test clock pays this wait, build+up (~40s)
# and the 30s setup window, so 45s leaves the arithmetic inside the clock.
STACK_LOCK_WAIT_SECONDS = 45.0


def git_common_dir(args: list[str]) -> str:
    """The absolute git common dir every worktree of this repo shares."""
    output = run_git(*args, root=REPO_ROOT)
    if output is None:
        raise RuntimeError(f"git {' '.join(args)} failed in {REPO_ROOT}")
    return output.decode("utf-8").strip()


def stack_lock_path() -> Path:
    """The one stack lock every worker and every worktree resolves: the battery lock's dir."""
    return battery_lock.battery_lock_path(git_common_dir).with_name(STACK_LOCK_NAME)


def refuse_held_stack(lock_path: Path) -> AssertionError:
    """The failure naming the peer that kept the stack lock, so a red run says who held it."""
    holder = battery_lock.holder_pid(lock_path, 1)
    return AssertionError(
        f"another egress stack held {lock_path.name} for {STACK_LOCK_WAIT_SECONDS:.0f}s "
        f"(holder_pid={holder if holder is not None else 'none'}); the topology rows share one "
        f"stack, so retry once it is down"
    )
