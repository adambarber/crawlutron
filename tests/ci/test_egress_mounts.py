"""The stack's bind-mount dirs admit the container's non-root user (#2347).

Docker creates a missing bind source root-owned, and the image's service runs
as appuser, so its database could not be opened and the container crash-looped.
"""

from __future__ import annotations

from pathlib import Path

from tests.ci._egress_health import BIND_MOUNTS, prepare_bind_mounts


def test_bind_mount_dirs_are_created_writable(tmp_path: Path) -> None:
    """A fresh checkout gets both dirs, each writable by anyone including appuser."""
    prepare_bind_mounts(tmp_path)
    for name in BIND_MOUNTS:
        mount = tmp_path / name
        assert mount.is_dir()
        assert mount.stat().st_mode & 0o777 == 0o777


def test_bind_mount_dirs_are_repaired_when_present_read_only(tmp_path: Path) -> None:
    """A root-owned or read-only dir (the Docker-created shape) is repaired, not trusted."""
    for name in BIND_MOUNTS:
        (tmp_path / name).mkdir()
        (tmp_path / name).chmod(0o500)
    prepare_bind_mounts(tmp_path)
    for name in BIND_MOUNTS:
        assert (tmp_path / name).stat().st_mode & 0o222 == 0o222
