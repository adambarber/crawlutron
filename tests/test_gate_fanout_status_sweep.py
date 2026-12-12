"""The status-directory sweep: a vanished sibling is a skip, never a fan-out failure.

Split from test_gate_fanout_runtime.py so each file keeps its own seam: the sweep
deletes stale status files, and the rest of the runtime pins wait/kill/publish.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from scripts import gate_fanout


def test_a_status_file_that_vanishes_mid_sweep_is_skipped_not_failed(tmp_path, monkeypatch) -> None:
    """Kills the crash-on-race mutant: a sibling child removes its own status file
    between the listing and the stat, which is a skip, never a fan-out failure."""
    status = tmp_path / "key"
    status.mkdir()
    stale = status / "old.rc"
    gone = status / "gone.rc"
    stale.write_text("0", encoding="utf-8")
    gone.write_text("0", encoding="utf-8")
    os.utime(stale, (0, 0))
    os.utime(gone, (0, 0))
    real_stat = Path.stat

    def racing_stat(self: Path, *args, **kwargs):
        if self.name == "gone.rc":
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", racing_stat)

    gate_fanout._purge(status, time.time())
    assert not stale.exists(), "a stale file beside the vanished one must still be purged"


def test_the_sweep_is_order_independent_and_keeps_fresh_files(tmp_path, monkeypatch) -> None:
    """Kills the order-dependence mutant: the vanished file is yielded FIRST and LAST,
    and a fresh sibling must survive either way -- a sweep whose result depends on
    directory order would purge a file one ordering and keep it the next."""
    status = tmp_path / "key"
    status.mkdir()
    gone = status / "gone.rc"
    stale = status / "old.rc"
    fresh = status / "new.rc"
    for path in (gone, stale, fresh):
        path.write_text("0", encoding="utf-8")
    os.utime(gone, (0, 0))
    os.utime(stale, (0, 0))
    real_stat = Path.stat

    def racing_stat(self: Path, *args, **kwargs):
        if self.name == "gone.rc":
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    for order in ((gone, stale, fresh), (fresh, stale, gone)):
        monkeypatch.setattr(Path, "iterdir", lambda self, _o=order: iter(_o))
        monkeypatch.setattr(Path, "stat", racing_stat)
        gate_fanout._purge(status, time.time())
        assert not stale.exists(), f"the stale file must be purged in order {[p.name for p in order]}"
        assert fresh.exists(), f"the fresh file must survive in order {[p.name for p in order]}"
        stale.write_text("0", encoding="utf-8")
        os.utime(stale, (0, 0))


def test_a_real_stat_error_still_fails_the_sweep_loudly(tmp_path, monkeypatch) -> None:
    """The other half: only the vanished-file race is tolerated -- any other stat error
    must raise, so 'skipped' cannot swallow a permission fault."""
    status = tmp_path / "key"
    status.mkdir()
    (status / "old.rc").write_text("0", encoding="utf-8")
    real_stat = Path.stat

    def refusing_stat(self: Path, *args, **kwargs):
        if self.name == "old.rc":
            raise PermissionError(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", refusing_stat)

    with pytest.raises(PermissionError):
        gate_fanout._purge(status, time.time())
