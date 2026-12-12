"""Crash-safe file writes: one audited mkstemp + fsync + replace dance.

Every disk write goes through :func:`atomic_write_text` so the mid-write-corrupt-file
crash class is closed in exactly one place.
"""

from __future__ import annotations

import codecs
import errno
import fcntl
import os
import tempfile
from pathlib import Path


class AtomicWriteContended(OSError):
    """The temp file's advisory lock is held: another writer owns this path right now."""


def atomic_write_text(path: str | Path, data: str, *, encoding: str = "utf-8", durable: bool = True) -> None:
    """Write ``data`` to ``path`` atomically (temp + fsync + replace); ``durable=False``
    skips the fsyncs for best-effort stores (caches, exports): the replace can be lost
    whole to power loss, never half-written.
    """
    target = Path(path)
    # Validate before any fd exists: fdopen must not fail after taking ownership.
    codecs.lookup(encoding)
    parent = target.parent
    if str(parent):
        os.makedirs(parent, exist_ok=True)
    directory = str(parent) or "."
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=f".{target.name}.", suffix=".tmp")
    try:
        fh = os.fdopen(fd, "w", encoding=encoding)
        fd = -1  # the file object owns the descriptor from here on
        with fh:
            # Hold an advisory lock on the temp file so a concurrent sweep can tell
            # a live write from a SIGKILL orphan (age alone is not ownership).
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise AtomicWriteContended(f"atomic write contended for {target}") from exc
            fh.write(data)
            fh.flush()
            if durable:
                os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        if durable:
            _fsync_parent(parent)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    finally:
        if fd != -1:
            _close_unless_taken(fd)


def _close_unless_taken(fd: int) -> None:
    """Close the raw temp fd unless a failed ``fdopen`` already did.

    The encoding is pre-validated, so this guards a residual post-ownership failure.
    """
    try:
        os.fstat(fd)
    except OSError as exc:
        if exc.errno != errno.EBADF:
            raise
        return
    os.close(fd)


def _fsync_parent(parent: Path) -> None:
    """Fsync the parent directory so a rename survives power loss.
    The replace alone is not durable: the rename lands in the directory's
    journal, so the directory itself must be fsynced to flush it."""
    dir_fd = os.open(str(parent or "."), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
