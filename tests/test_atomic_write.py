"""atomic_write chokepoint contract: every disk write is crash-safe. One helper,
one audited mkstemp + fsync + os.replace dance, replacing the cookie jar's
hand-rolled copy and ContentCache's bare ``path.write_text``.
"""

from __future__ import annotations

import errno
import fcntl
import os
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from crawlutron.safety.atomic_write import AtomicWriteContended, atomic_write_text


class _TempFdWatch:
    """Record every mkstemp descriptor; optionally refuse the first temp-lock attempt."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, contend: bool) -> None:
        self.fds: list[int] = []
        self.paths: list[str] = []
        self._refuse_next = contend
        real_mkstemp = tempfile.mkstemp
        real_flock = fcntl.flock

        def _recording_mkstemp(
            suffix: str = "", prefix: str = "", dir: str | None = None, text: bool = False
        ) -> tuple[int, str]:
            fd, path = real_mkstemp(suffix=suffix, prefix=prefix, dir=dir, text=text)
            self.fds.append(fd)
            self.paths.append(path)
            return fd, path

        def _flock_or_refuse(fd: int, operation: int) -> None:
            if self._refuse_next:
                self._refuse_next = False
                raise BlockingIOError(errno.EWOULDBLOCK, "planted contention")
            real_flock(fd, operation)

        monkeypatch.setattr(tempfile, "mkstemp", _recording_mkstemp)
        monkeypatch.setattr(fcntl, "flock", _flock_or_refuse)


def _assert_temp_fd_closed(watch: _TempFdWatch) -> None:
    """Assert the one recorded temp fd was closed."""
    assert len(watch.fds) == 1
    with pytest.raises(OSError):
        os.fstat(watch.fds[0])


def _counting_fsync(real_fsync, calls: list[int]):
    """The fsync double: record, delegate, return the delegate's answer."""

    def _fsync(fd: int) -> object:
        calls.append(fd)
        return real_fsync(fd)

    return _fsync


def _watch_fsync(monkeypatch, calls: list[int]) -> None:
    """Count ``os.fsync`` calls without dropping them, so durability is observable."""
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", _counting_fsync(real_fsync, calls))


class TestAtomicWrite:
    def test_roundtrip_exact_content(self, tmp_path):
        target = tmp_path / "a.json"
        atomic_write_text(target, '{"k": 1}')
        assert target.read_text() == '{"k": 1}'

    def test_no_temp_files_left_behind(self, tmp_path):
        atomic_write_text(tmp_path / "a.json", "x")
        assert list(tmp_path.iterdir()) == [tmp_path / "a.json"]

    def test_failed_replace_keeps_original_and_cleans_temp(self, tmp_path):
        target = tmp_path / "a.json"
        target.write_text("original")
        with mock.patch("os.replace", side_effect=OSError("disk gone")):
            with pytest.raises(OSError):
                atomic_write_text(target, "new-content")
        assert target.read_text() == "original"
        assert list(tmp_path.iterdir()) == [target]
        assert not list(tmp_path.glob(".*.tmp"))

    def test_creates_missing_parent_dirs(self, tmp_path):
        target = tmp_path / "sub" / "dir" / "a.json"
        atomic_write_text(target, "x")
        assert target.read_text() == "x"

    def test_rejected_by_os_umask(self, tmp_path):
        # Unwritable directory surfaces the OSError (no silent swallow).
        target = tmp_path / "a.json"
        with mock.patch("os.fdopen", side_effect=OSError("denied")):
            with pytest.raises(OSError):
                atomic_write_text(target, "x")
        assert not target.exists()
        assert not list(tmp_path.glob(".*.tmp"))

    def test_default_write_fsyncs_file_and_parent(self, tmp_path, monkeypatch):
        """The default is durable: the temp file and the parent rename both fsync."""
        calls: list[int] = []
        _watch_fsync(monkeypatch, calls)
        atomic_write_text(tmp_path / "a.json", "x")
        assert len(calls) == 2, f"file + parent must fsync, got {len(calls)}"

    def test_best_effort_write_skips_fsync(self, tmp_path, monkeypatch):
        """``durable=False`` writes the replace but pays no fsync: a best-effort
        store loses the entry whole to power loss, never half-written (#357)."""
        calls: list[int] = []
        _watch_fsync(monkeypatch, calls)
        atomic_write_text(tmp_path / "a.json", "x", durable=False)
        assert (tmp_path / "a.json").read_text() == "x"
        assert calls == [], f"a best-effort write must not fsync, got {len(calls)}"


def test_a_contended_temp_lock_refuses_typed_and_closes_the_fd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the raw-fd mutant: contention is a typed refusal and the temp fd is closed."""
    watch = _TempFdWatch(monkeypatch, contend=True)
    with pytest.raises(AtomicWriteContended) as raised:
        atomic_write_text(tmp_path / "a.json", "x")
    _assert_temp_fd_closed(watch)
    assert not os.path.exists(watch.paths[0]), "the contended write left its temp file"
    assert str(tmp_path / "a.json") in str(raised.value)


def test_an_uncontended_write_closes_the_temp_fd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The quiet row: a normal write closes its temp fd and lands the content."""
    watch = _TempFdWatch(monkeypatch, contend=False)
    atomic_write_text(tmp_path / "a.json", "x")
    with pytest.raises(OSError):
        os.fstat(watch.fds[0])


def test_a_failed_file_object_handover_still_closes_the_temp_fd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the fdopen-window mutant: the raw descriptor closes even when the file object never exists."""
    watch = _TempFdWatch(monkeypatch, contend=False)

    def _raising_fdopen(fd: int, *args: object, **kwargs: object) -> object:
        raise OSError("denied")

    monkeypatch.setattr(os, "fdopen", _raising_fdopen)
    with pytest.raises(OSError):
        atomic_write_text(tmp_path / "a.json", "x")
    _assert_temp_fd_closed(watch)
    assert not os.path.exists(watch.paths[0])


def test_a_failed_fdopen_that_closed_the_fd_surfaces_the_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the blind-close mutant: a close-then-raise fdopen reports its own error, never EBADF."""
    watch = _TempFdWatch(monkeypatch, contend=False)

    def _closing_fdopen(fd: int, *args: object, **kwargs: object) -> object:
        os.close(fd)
        raise LookupError("unknown encoding")

    monkeypatch.setattr(os, "fdopen", _closing_fdopen)
    with pytest.raises(LookupError):
        atomic_write_text(tmp_path / "a.json", "x")
    _assert_temp_fd_closed(watch)


def test_an_unknown_encoding_is_refused_before_the_temp_file_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the late-encoding-validation mutant: no fd is created for a bad encoding."""
    watch = _TempFdWatch(monkeypatch, contend=False)
    with pytest.raises(LookupError):
        atomic_write_text(tmp_path / "a.json", "x", encoding="no-such-codec")
    assert watch.fds == [], "the encoding was validated only after the temp file existed"


def test_an_unknown_encoding_never_closes_a_reused_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the fstat-reuse mutant: a failed fdopen must not close a reused number."""
    decoys: list[int] = []

    def _reusing_fdopen(fd: int, *args: object, **kwargs: object) -> object:
        os.close(fd)
        decoy, _ = tempfile.mkstemp()  # the lowest free number: the one just closed
        decoys.append(decoy)
        raise LookupError("unknown encoding")

    monkeypatch.setattr(os, "fdopen", _reusing_fdopen)
    with pytest.raises(LookupError):
        atomic_write_text(tmp_path / "a.json", "x", encoding="no-such-codec")
    for decoy in decoys:
        os.fstat(decoy)  # still open: the number was reused, not ours to close
        os.close(decoy)
