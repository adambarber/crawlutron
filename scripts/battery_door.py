"""The second door onto the battery admission: three ~1.1 GB xdist workers, ONE at a time.

Every door funnels here; the owner ruling of 2026-12-28 allows one battery at once
(``scripts.gate_fanout`` admits the commit battery) and the worker cap bounds its cores.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from scripts import battery_lock
from utils.paths import REPO_ROOT

WAIT_ENV = "BATTERY_DOOR_WAIT_SECONDS"
#: Seconds a door waits for a slot before refusing: above one contended battery
#: (measured 576s at two workers; 3-worker ~35% faster) plus queue headroom.
DEFAULT_WAIT_SECONDS = "900"
EXIT_REFUSED = 2


def _wait_seconds() -> float:
    """The door's wait budget; a value that is not a non-negative number refuses."""
    return battery_lock.parse_wait(os.environ.get(WAIT_ENV, DEFAULT_WAIT_SECONDS), WAIT_ENV)


def _git_capture(args: list[str]) -> str:
    """The read-only git door the lock path is derived from."""
    git_bin = shutil.which("git")
    if git_bin is None:
        raise RuntimeError("git not found on PATH: cannot derive the battery lock")
    return subprocess.run(
        [git_bin, *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def run_locked(command: Sequence[str], lock_path: Path) -> int:
    """Hold the battery lock, run ``command`` to completion, then release it."""
    started = time.monotonic()
    fd = battery_lock.acquire_battery_lock(lock_path, _wait_seconds())
    if fd is None:
        holder = battery_lock.holder_pid(lock_path)
        print(
            battery_lock.held_line(
                time.monotonic() - started,
                _wait_seconds(),
                holder,
                prefix="battery door",
                knob=WAIT_ENV,
            ),
            file=sys.stderr,
        )
        return battery_lock.EXIT_HELD
    try:
        return subprocess.run(list(command), cwd=REPO_ROOT, pass_fds=(fd,), check=False).returncode
    finally:
        os.close(fd)


def main(argv: Sequence[str] | None = None) -> int:
    command = list(sys.argv[1:] if argv is None else argv)
    if not command:
        print("battery door: no command; invoke as 'battery_door.py <command> [args]'", file=sys.stderr)
        return EXIT_REFUSED
    try:
        lock_path = battery_lock.battery_lock_path(_git_capture)
        return run_locked(command, lock_path)
    except ValueError as refusal:
        print(f"battery door: {refusal}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
