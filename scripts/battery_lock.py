"""The battery admission: at most ONE battery at a time, with a caller-set wait.

Owner ruling 2026-12-28: one battery of at most three xdist workers runs at once
on the shared machine. Slot inodes live in the shared git dir; child inherits the hold.
"""

from __future__ import annotations

import fcntl
import math
import os
import time
from collections.abc import Callable
from pathlib import Path

from scripts.walk_primitives import read_file_text

BATTERY_HOOK_ID = "battery"
BATTERY_WAIT_ENV = "GATE_FANOUT_BATTERY_WAIT_SECONDS"
FAIL_HELD = "LOCK_HELD"
EXIT_HELD = 75
LOCK_NAME = "battery-gate.lock"
#: Concurrent batteries the owner ruling admits: the cap is this module's, never a caller's.
BATTERY_SLOTS = 1
LOCK_POLL_SECONDS = 0.2


def battery_wait_seconds(wall: float) -> float:
    """The caller's wait budget: the wall in force unless the knob declares one.

    ``0`` is legal (try once, refuse at once if held); a value that is not a
    number, not finite, or negative refuses here, naming the variable it came from.
    """
    text = os.environ.get(BATTERY_WAIT_ENV, "")
    return wall if not text else parse_wait(text, BATTERY_WAIT_ENV)


def parse_wait(text: str, name: str) -> float:
    """A wait budget read from a caller's own declaration, refused by name."""
    try:
        wait = float(text)
    except ValueError:
        raise ValueError(f"{name}={text!r} is not a number of seconds") from None
    if not (math.isfinite(wait) and wait >= 0):
        raise ValueError(f"{name}={text!r} is not a non-negative number of seconds")
    return wait


def read_holder(path: Path) -> int | None:
    """The pid a lock or pid file records, or None while absent, empty or unusable.

    Anything that is not a positive decimal is "no child of ours", so a stale or
    foreign pidfile can never name a live process group.
    """
    if not path.is_file():
        return None
    text = read_file_text(path).strip()
    # Length-bounded ASCII digits also keeps int() clear of Python's digit guard.
    if not (text.isascii() and text.isdigit() and len(text) <= 10):
        return None
    pid = int(text)
    return pid if pid > 0 else None


def battery_lock_path(capture: Callable[[list[str]], str]) -> Path:
    """The one lock every worktree of this repo shares, inside the git dir it derives.

    ``capture`` is the read-only git door. The absolute common dir is required
    because a worktree's ``.git`` is a file, and the lock must never reach status.
    """
    common = capture(["rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
    return Path(common) / LOCK_NAME


def slot_paths(path: Path, slots: int) -> tuple[Path, ...]:
    """The inodes one admission may hold, in acquisition order.

    An exclusive admission is the path itself, so its one holder record and any
    reader that already names it stay valid; a shared admission is its slot files.
    """
    if slots == 1:
        return (path,)
    return tuple(path.with_name(f"{path.name}.{slot}") for slot in range(slots))


def read_holders(path: Path, slots: int = BATTERY_SLOTS) -> list[int]:
    """Every pid a live holder records across ``slots``; a stale record is skipped."""
    recorded = (read_holder(slot) for slot in slot_paths(path, slots))
    return [pid for pid in recorded if pid is not None and _alive(pid)]


def holder_pid(path: Path, slots: int = BATTERY_SLOTS) -> int | None:
    """One live holder to name in a refusal: the first slot that records a live pid."""
    return next(iter(read_holders(path, slots)), None)


def _alive(pid: int) -> bool:
    """True while a process named by ``pid`` exists; signal 0 probes and never sends.

    An unrepresentable pid overflows the syscall and a process owned by another
    user answers EPERM: neither is a holder of ours, so both read as not alive.
    """
    try:
        os.kill(pid, 0)
    except (OSError, OverflowError):
        return False
    return True


def battery_spawn_planned(status_dir: Path, only: str | None, child_running: Callable[[Path], bool]) -> bool:
    """True when this run would spawn the battery child, so it must take a slot first."""
    if only is not None and only != BATTERY_HOOK_ID:
        return False
    if (status_dir / f"{BATTERY_HOOK_ID}.rc").is_file():
        return False
    return not child_running(status_dir / f"{BATTERY_HOOK_ID}.pid")


def _open_slot(slot: Path) -> int | None:
    """An fd holding one slot's flock with our pid written, or None when it is taken.

    The module's one raw open: a flock needs an fd, admitted by (file, function). A
    dead holder's pid without a flock is overwritten, so a stale record is reaped.
    """
    fd = os.open(slot, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    return fd


def acquire_slots(path: Path, wait: float, slots: int) -> int | None:
    """Hold one of ``slots`` admissions for up to ``wait`` seconds; None means retry later.

    The returned fd is inherited by the battery child, so the hold lasts exactly the
    battery's lifetime: a killed child releases it by kernel semantics, no stale repair.
    """
    deadline = time.monotonic() + wait
    while True:
        for slot in slot_paths(path, slots):
            fd = _open_slot(slot)
            if fd is not None:
                return fd
        if time.monotonic() >= deadline:
            return None
        time.sleep(LOCK_POLL_SECONDS)


def acquire_battery_lock(path: Path, wait: float) -> int | None:
    """One of the battery's single-machine admission slots: the cap is the owner ruling, not a caller's."""
    return acquire_slots(path, wait, BATTERY_SLOTS)


def acquire_exclusive_lock(path: Path, wait: float) -> int | None:
    """The one-holder admission a one-user resource pins (the egress stack)."""
    return acquire_slots(path, wait, 1)


def held_line(
    waited: float,
    budget: float,
    holder: int | None,
    prefix: str = "gate fanout",
    knob: str = BATTERY_WAIT_ENV,
) -> str:
    """The refusal line: how long we waited, the budget, the holder, the cap, the caller's knob."""
    return (
        f"{prefix}: battery {FAIL_HELD} waited={waited:.1f}s budget={budget:.0f}s "
        f"holder_pid={holder if holder is not None else 'none'} cap={BATTERY_SLOTS} \u2014 "
        f"at most {BATTERY_SLOTS} battery at once per machine; retry later "
        f"(set {knob}=<seconds> to hang up sooner)"
    )
