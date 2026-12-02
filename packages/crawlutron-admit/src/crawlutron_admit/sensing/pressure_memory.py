"""Memory-adaptive admission control (#self-tuning): senses its ceiling (cgroup
limit or total RAM) and current usage, throttling batch dispatch so aggregate memory
rides near a target (~92%), scaling down smoothly below the hard ceiling and pausing at it.
"""

from __future__ import annotations

import ctypes
import os
import resource
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

from crawlutron_admit.sensing.cgroup_sense import read_int

# Target 0.85 leaves ~0.45 GiB headroom against first-batch burst overshoot; the hard
# ceiling still leaves a safety margin before OOM.
_DEFAULT_TARGET = 0.85
_DEFAULT_HARD = 0.92

# When no ceiling can be sensed (no cgroup files; sysconf without /proc), the
# gate stands on THIS floor instead of collapsing to 0 (that ran it open, #C11).
_CONSERVATIVE_CEILING_BYTES = 1 << 30


@dataclass(frozen=True)
class MemoryStats:
    total_bytes: int
    used_bytes: int


def _total_system_ram() -> int:
    """Total physical RAM (host fallback when no cgroup limit applies)."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError):
        return 0


def _own_rss_bytes(current_rss: Callable[[], int | None] | None = None) -> int:
    """Own usage in bytes from the CURRENT resident set, never the lifetime peak.

    The reader is a parameter so a test can drive the drop-after-release path.
    """
    return _bounded_current_rss(_current_rss_bytes if current_rss is None else current_rss)


def _peak_rss_bytes() -> int:
    """The lifetime peak resident set in bytes (macOS BYTES, Linux KiB)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def _current_rss_bytes() -> int | None:
    """The process's current resident set in bytes, or None when the read fails.
    On macOS, resident_size may stay high under allocator caching until munmap.
    """
    return _darwin_resident_bytes() if sys.platform == "darwin" else _linux_resident_bytes()


def _linux_resident_bytes() -> int | None:
    """Resident pages from /proc/self/statm, in bytes."""
    try:
        with open("/proc/self/statm") as fh:
            resident_pages = int(fh.read().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, IndexError, ValueError):
        return None


class _MachTaskBasicInfo(ctypes.Structure):
    """The macOS ``mach_task_basic_info_data_t`` prefix carrying ``resident_size``."""

    _fields_ = [
        ("virtual_size", ctypes.c_uint64),
        ("resident_size", ctypes.c_uint64),
        ("resident_size_max", ctypes.c_uint64),
        ("user_time", ctypes.c_int32 * 2),
        ("system_time", ctypes.c_int32 * 2),
        ("policy", ctypes.c_int32),
        ("suspend_count", ctypes.c_int32),
    ]


def _darwin_resident_bytes() -> int | None:
    """``resident_size`` from mach task basic info, via ctypes (no new dependency)."""
    try:
        libc = ctypes.CDLL(None)
        libc.mach_task_self.restype = ctypes.c_uint32
        info = _MachTaskBasicInfo()
        count = ctypes.c_uint32(ctypes.sizeof(info) // ctypes.sizeof(ctypes.c_int))
        status = libc.task_info(
            libc.mach_task_self(),
            ctypes.c_int(20),  # MACH_TASK_BASIC_INFO
            ctypes.byref(info),
            ctypes.byref(count),
        )
        return int(info.resident_size) if status == 0 else None
    except Exception:
        return None


def _bounded_current_rss(current_rss: Callable[[], int | None]) -> int:
    """Current bytes clamped by the lifetime peak, which stands in on a failed read."""
    peak = _peak_rss_bytes()
    try:
        current = current_rss()
    except Exception:
        return peak
    if current is None or current <= 0:
        return peak
    return min(current, peak) if peak > 0 else current


def read_memory_stats(
    cgroup_root: str = "/sys/fs/cgroup",
    *,
    total_ram: int | None = None,
    current_rss: Callable[[], int | None] | None = None,
) -> MemoryStats:
    """Current (limit, usage) in bytes; cgroup v2 -> v1 -> host-RAM fallbacks.

    ``total_ram`` overrides the detected host figure; ``current_rss`` is the
    host-fallback usage seam a test supplies.
    """
    total_ram = _total_system_ram() if total_ram is None else total_ram

    # cgroup v2
    v2_max = read_int(os.path.join(cgroup_root, "memory.max"))
    v2_cur = read_int(os.path.join(cgroup_root, "memory.current"))
    if v2_max is not None and v2_cur is not None:
        return MemoryStats(total_bytes=v2_max, used_bytes=v2_cur)

    # cgroup v1
    v1_max = read_int(os.path.join(cgroup_root, "memory", "memory.limit_in_bytes"))
    v1_cur = read_int(os.path.join(cgroup_root, "memory", "memory.usage_in_bytes"))
    if v1_max is not None and v1_cur is not None and 0 < v1_max < total_ram:
        return MemoryStats(total_bytes=v1_max, used_bytes=v1_cur)

    # An unknowable ceiling fails CLOSED (#C11): the conservative floor keeps
    # the gate a gate; total_ram==0 here is sensor refusal, not "no memory".
    total_bytes = total_ram or _CONSERVATIVE_CEILING_BYTES
    # Usage never exceeds the ceiling it is measured against: an honest fraction
    # of total_bytes, even when RSS rides above the conservative constant under load.
    return MemoryStats(total_bytes=total_bytes, used_bytes=min(_own_rss_bytes(current_rss), total_bytes))


def batch_scale(used: float, total: float, target: float, hard: float | None = None) -> float:
    """Dispatch multiplier for current pressure.

    <= target -> 1.0 (full speed); target..hard -> linear down to 0; >= hard -> 0
    (caller must pause until usage drains). A zero ceiling is a caller lie -- refuse.
    """
    if total <= 0:
        raise ValueError(f"batch_scale needs a positive ceiling, got {total=}")
    if hard is None:
        hard = min(0.999, target + 0.05)
    ratio = used / total
    if ratio <= target:
        return 1.0
    if ratio >= hard:
        return 0.0
    span = hard - target
    return max(0.0, 1.0 - (ratio - target) / span)


class ResourceGauge:
    """Base admission gauge for one bounded resource: ``usage_ratio`` observes one
    pressure signal and yields both the batch-scale factor and saturation wait, so they
    cannot drift. ``usage_ratio`` is injected data; subclasses override only ``_read_usage``.
    """

    _default_target: float
    _default_hard: float

    def __init__(
        self,
        target: float | None = None,
        *,
        hard: float | None = None,
        poll_seconds: float = 0.1,
        max_wait_seconds: float = 30.0,
        cgroup_root: str = "/sys/fs/cgroup",
        clock: Callable[[], float] = time.monotonic,
        usage_ratio: Callable[[], float] | None = None,
    ):
        use_default_target = target is None
        if target is None:
            target = self._default_target
        if hard is None and use_default_target:
            hard = self._default_hard
        self.target = target
        self.hard = self._hard(target) if hard is None else hard
        self.poll_seconds = poll_seconds
        self.max_wait_seconds = max_wait_seconds
        self.cgroup_root = cgroup_root
        self.clock = clock
        # Assigned after _hard so an injected sensor cannot be re-derived from
        # a target it does not control.
        self.usage_ratio = self._read_usage if usage_ratio is None else usage_ratio
        # No usage signal at all (no override, no injected sensor) is a
        # construction error, not a first-dispatch NotImplementedError.
        if usage_ratio is None and type(self)._read_usage is ResourceGauge._read_usage:
            raise TypeError(
                f"{type(self).__name__} has no usage signal: override _read_usage() or inject usage_ratio"
            )

    def _read_usage(self) -> float:
        """Current pressure as a fraction of the resource ceiling -- the real reading
        and default behind ``usage_ratio``; subclasses override this and nothing else.
        Return 0.0 when there is no measured ceiling to defend, so the gate stays open.
        """
        raise NotImplementedError

    @staticmethod
    def _hard(target: float) -> float:
        return min(0.999, target + 0.05)

    def batch_scale_factor(self) -> float:
        return batch_scale(self.usage_ratio(), 1.0, self.target, hard=self.hard)

    def headroom_fraction(self) -> float:
        """Fraction of the resource ceiling still available before the hard limit.
        1.0 when unbounded or below target (full headroom); 0.0 at the hard ceiling;
        the linear fraction remaining between target and hard.
        """
        usage = self.usage_ratio()
        if usage >= self.hard:
            return 0.0
        if usage <= self.target:
            return 1.0
        return max(0.0, 1.0 - (usage - self.target) / (self.hard - self.target))


class MemoryGate(ResourceGauge):
    """Global admission gate consulted before each crawl batch dispatch.
    Beyond the trailing ``memory.current`` fraction, it tracks the *rate of change*
    so a fast climb throttles early, anticipating pressure before a spike blows past the hard ceiling.
    """

    _default_target = _DEFAULT_TARGET
    _default_hard = _DEFAULT_HARD

    _prev_ratio: float | None = None
    _prev_time: float = 0.0
    _slope: float = 0.0

    # How much of a fast climb to fold into the leading estimate (capped).
    _MAX_ANTICIPATION = 0.15

    def _read_usage(self) -> float:
        """Current trailing fraction. Pure read: never mutates slope
        state, so interleaved readiness/metrics/wait readers cannot perturb
        the dispatch estimator's slope series."""
        stats = read_memory_stats(cgroup_root=self.cgroup_root)
        # Unreachable through read_memory_stats (its floor owns unknowable
        # ceilings); if a caller lies with a 0 total, fail CLOSED, not open.
        return stats.used_bytes / stats.total_bytes if stats.total_bytes > 0 else 1.0

    def _track_slope(self, ratio: float) -> None:
        """Advance the climb-rate series. Only the leading estimate calls
        this, so the series reflects consecutive estimator samples."""
        now = time.monotonic()
        if self._prev_ratio is not None:
            dt = now - self._prev_time
            if dt > 0:
                # per-second change; clamp so a single noisy sample cannot spike it.
                self._slope = max(-1.0, min(1.0, (ratio - self._prev_ratio) / dt))
        else:
            self._slope = 0.0
        self._prev_ratio = ratio
        self._prev_time = now

    def leading_usage_ratio(self) -> float:
        """Trailing fraction plus a capped anticipation of the climb rate.

        Only used by the dispatch scale factor, never by the hard-ceiling wait.
        """
        raw = self.usage_ratio()
        self._track_slope(raw)
        if raw >= self.hard:
            return raw
        # If usage is rising, add up to _MAX_ANTICIPATION so we throttle early.
        anticipation = max(0.0, self._slope) * 0.5  # half-life-ish damping
        return min(self.hard, raw + min(self._MAX_ANTICIPATION, anticipation))

    def batch_scale_factor(self) -> float:
        # Use the leading estimate (trailing + climb anticipation) so a fast
        # memory climb throttles dispatch before it reaches the hard ceiling.
        return batch_scale(self.leading_usage_ratio(), 1.0, self.target, hard=self.hard)
