"""Memory pressure tracks CURRENT usage, never the lifetime peak RSS (#1158)."""

from __future__ import annotations

import ctypes
import io
import os
import resource
import sys
from types import SimpleNamespace

import pytest

from crawlutron_admit.sensing import pressure_memory as pm
from crawlutron_admit.sensing.pressure_memory import batch_scale, read_memory_stats


def _pin_peak(monkeypatch: pytest.MonkeyPatch, peak_bytes: int) -> None:
    """Pin ``ru_maxrss`` (bytes on macOS, KiB elsewhere) for the sanity bound."""
    ru_maxrss = peak_bytes if sys.platform == "darwin" else peak_bytes // 1024
    monkeypatch.setattr(resource, "getrusage", lambda _who: SimpleNamespace(ru_maxrss=ru_maxrss))


def _stats(live: dict[str, int], *, total: int):
    """Read the host-RAM fallback through a deterministic current-RSS seam."""
    return read_memory_stats(cgroup_root="/nonexistent", total_ram=total, current_rss=lambda: live["bytes"])


def test_usage_falls_when_current_rss_drops(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transient spike is released: the next reading must report the lower usage."""
    _pin_peak(monkeypatch, 4 << 30)
    live = {"bytes": 3 << 30}
    high = _stats(live, total=4 << 30)
    live["bytes"] = 1 << 30
    low = _stats(live, total=4 << 30)
    assert high.used_bytes == 3 << 30
    assert low.used_bytes == 1 << 30
    assert low.used_bytes < high.used_bytes


def test_peak_rss_is_only_an_upper_sanity_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """A current reading above the recorded peak cannot be honest; clamp to the peak."""
    _pin_peak(monkeypatch, 1 << 20)
    stats = _stats({"bytes": 900 << 20}, total=1 << 30)
    assert stats.used_bytes == 1 << 20


def test_pressure_recovers_after_a_transient_spike(monkeypatch: pytest.MonkeyPatch) -> None:
    """The batch scale pauses at the spike and returns to full speed after release."""
    _pin_peak(monkeypatch, 2 << 30)
    live = {"bytes": 950 << 20}
    high = _stats(live, total=1 << 30)
    live["bytes"] = 100 << 20
    low = _stats(live, total=1 << 30)
    assert batch_scale(high.used_bytes / high.total_bytes, 1.0, 0.85, 0.92) == 0.0
    assert batch_scale(low.used_bytes / low.total_bytes, 1.0, 0.85, 0.92) == 1.0


def test_linux_resident_bytes_parses_statm(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Linux reader runs on macOS through the host-fallback door."""
    page = os.sysconf("SC_PAGE_SIZE")
    monkeypatch.setattr(pm.sys, "platform", "linux")
    monkeypatch.setattr(pm, "open", lambda _path: io.StringIO("9000 1234 0 0 0 0 0"), raising=False)
    stats = read_memory_stats(cgroup_root="/nonexistent", total_ram=4 << 30)
    assert stats.used_bytes == 1234 * page


def test_linux_resident_bytes_refuses_short_or_unreadable_statm(monkeypatch: pytest.MonkeyPatch) -> None:
    """A truncated or unreadable statm is a failed reading, never a wrong number."""
    monkeypatch.setattr(pm.sys, "platform", "linux")
    _pin_peak(monkeypatch, 2 << 30)
    monkeypatch.setattr(pm, "open", lambda _path: io.StringIO("1"), raising=False)
    short = read_memory_stats(cgroup_root="/nonexistent", total_ram=4 << 30)
    assert short.used_bytes == 2 << 30

    def _unreadable(_path: str) -> io.StringIO:
        raise OSError("no /proc here")

    monkeypatch.setattr(pm, "open", _unreadable, raising=False)
    missing = read_memory_stats(cgroup_root="/nonexistent", total_ram=4 << 30)
    assert missing.used_bytes == 2 << 30


def test_darwin_resident_bytes_returns_none_when_mach_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing ctypes load is a failed reading, so the peak bound stands in."""
    monkeypatch.setattr(pm.sys, "platform", "darwin")
    _pin_peak(monkeypatch, 2 << 30)

    def _boom(_name: str) -> None:
        raise OSError("no libc")

    monkeypatch.setattr(ctypes, "CDLL", _boom)
    stats = read_memory_stats(cgroup_root="/nonexistent", total_ram=4 << 30)
    assert stats.used_bytes == 2 << 30


def _raising_reader() -> int:
    raise OSError("sensor died")


@pytest.mark.parametrize("reader", [_raising_reader, lambda: None, lambda: 0])
def test_unusable_current_read_falls_back_to_the_peak(monkeypatch: pytest.MonkeyPatch, reader) -> None:
    """A raising, empty, or zero reading stays honest and cannot report nothing."""
    _pin_peak(monkeypatch, 2 << 30)
    stats = read_memory_stats(cgroup_root="/nonexistent", total_ram=4 << 30, current_rss=reader)
    assert stats.used_bytes == 2 << 30
