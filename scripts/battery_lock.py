"""The machine-wide battery lock: one battery at a time, with a caller-set wait.

The lock inode lives inside the git common dir every worktree shares; the hold is
inherited by the battery child, so it lasts the battery's lifetime exactly.
"""

from __future__ import annotations

import fcntl
import math
import os
import time
from collections.abc import Callable
from pathlib import Path

BATTERY_HOOK_ID = "battery"
BATTERY_WAIT_ENV = "GATE_FANOUT_BATTERY_WAIT_SECONDS"
FAIL_HELD = "LOCK_HELD"
EXIT_HELD = 75
LOCK_NAME = "battery-gate.lock"
LOCK_POLL_SECONDS = 0.2


def battery_wait_seconds(wall: float) -> float:
    """The caller's wait budget: the wall in force unless the knob declares one.

    ``0`` is legal (try once, refuse at once if held); a value that is not a
    number, not finite, or negative refuses here, naming the variable it came from.
    """
    text = os.environ.get(BATTERY_WAIT_ENV, "")
    if not text:
        return wall
    try:
        wait = float(text)
    except ValueError:
        raise ValueError(f"{BATTERY_WAIT_ENV}={text!r} is not a number of seconds") from None
    if not (math.isfinite(wait) and wait >= 0):
        raise ValueError(f"{BATTERY_WAIT_ENV}={text!r} is not a non-negative number of seconds")
    return wait


def battery_lock_path(capture: Callable[[list[str]], str]) -> Path:
    """The one lock every worktree of this repo shares, inside the git dir it derives.

    ``capture`` is the read-only git door. The absolute common dir is required
    because a worktree's ``.git`` is a file, and the lock must never reach status.
    """
    common = capture(["rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
    return Path(common) / LOCK_NAME


def battery_spawn_planned(status_dir: Path, only: str | None, child_running: Callable[[Path], bool]) -> bool:
    """True when this run would spawn the battery child, so it must take the lock first."""
    if only is not None and only != BATTERY_HOOK_ID:
        return False
    if (status_dir / f"{BATTERY_HOOK_ID}.rc").is_file():
        return False
    return not child_running(status_dir / f"{BATTERY_HOOK_ID}.pid")


def acquire_battery_lock(path: Path, wait: float) -> int | None:
    """Hold the battery lock for up to ``wait`` seconds; None means hang up and retry later.

    The returned fd is inherited by the battery child, so the hold lasts exactly the
    battery's lifetime: a killed child releases it by kernel semantics, no stale-lock repair.
    """
    # Only gate_fanout's battery child takes this lock; direct pytest runs bypass it.
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(LOCK_POLL_SECONDS)
            continue
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        return fd


def held_line(waited: float, budget: float, holder: int | None) -> str:
    """The refusal line: how long we waited, the budget, the holder, and the knob."""
    return (
        f"gate fanout: battery {FAIL_HELD} waited={waited:.1f}s budget={budget:.0f}s "
        f"holder_pid={holder if holder is not None else 'none'} \u2014 the battery runs once per machine; "
        f"retry later (set {BATTERY_WAIT_ENV}=<seconds> to hang up sooner)"
    )
