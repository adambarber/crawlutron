"""Bind-mount dirs admit the container's non-root user; existing files are repaired too (#2347, #2456)."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

import tests.ci._egress_health as egress_health
from crawlutron.config.file_read import read_bytes
from scripts.walk_primitives import read_file_text
from tests.ci._egress_health import BIND_MOUNTS, prepare_bind_mounts


def _mode(path: Path) -> int:
    """Permission bits of one path."""
    return stat.S_IMODE(path.stat().st_mode)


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
        assert _mode(tmp_path / name) == 0o777


@pytest.mark.parametrize("mode", [0o400, 0o600, 0o644])
def test_existing_files_become_world_writable_with_bytes_preserved(tmp_path: Path, mode: int) -> None:
    """Kills skip-files and wrong-mode mutants: runner-owned files become 0666 untouched in content."""
    cache = tmp_path / "cache"
    logs = tmp_path / "logs"
    cache.mkdir()
    logs.mkdir()
    database = cache / "crawler.db"
    wal = cache / "crawler.db-wal"
    log = logs / "crawlutron.jsonl"
    database.write_bytes(b"sqlite-wal-bytes")
    wal.write_bytes(b"wal-frames")
    log.write_text("log line\n", encoding="utf-8")
    for path in (database, wal, log):
        path.chmod(mode)
    prepare_bind_mounts(tmp_path)
    assert read_bytes(database) == b"sqlite-wal-bytes"
    assert read_bytes(wal) == b"wal-frames"
    assert read_file_text(log) == "log line\n"
    for path in (database, wal, log):
        assert _mode(path) == 0o666


def test_nested_directories_and_files_inside_mounts_are_repaired(tmp_path: Path) -> None:
    """Kills top-level-only mutants: nested dirs become 0777 and nested files 0666."""
    nested_dir = tmp_path / "cache" / "nested"
    nested_dir.mkdir(parents=True)
    nested_dir.chmod(0o700)
    nested_file = nested_dir / "entry.bin"
    nested_file.write_bytes(b"payload")
    nested_file.chmod(0o600)
    prepare_bind_mounts(tmp_path)
    assert _mode(nested_dir) == 0o777
    assert _mode(nested_file) == 0o666
    assert read_bytes(nested_file) == b"payload"


def test_symlink_entry_target_is_left_untouched(tmp_path: Path) -> None:
    """Kills the follow-symlink mutant: a link inside cache must not chmod its target."""
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    outside.chmod(0o600)
    cache = tmp_path / "cache"
    cache.mkdir()
    link = cache / "linked.txt"
    link.symlink_to(outside)
    sibling = cache / "sibling.db"
    sibling.write_bytes(b"db")
    sibling.chmod(0o644)
    prepare_bind_mounts(tmp_path)
    assert link.is_symlink()
    assert _mode(outside) == 0o600
    assert read_bytes(outside) == b"secret"
    assert _mode(sibling) == 0o666


def test_symlink_mount_path_is_not_followed(tmp_path: Path) -> None:
    """Kills the follow-mount-symlink mutant: cache -> external dir stays untouched."""
    external = tmp_path / "external"
    external.mkdir()
    external.chmod(0o700)
    database = external / "crawler.db"
    database.write_bytes(b"db")
    database.chmod(0o600)
    (tmp_path / "cache").symlink_to(external)
    prepare_bind_mounts(tmp_path)
    assert (tmp_path / "cache").is_symlink()
    assert _mode(external) == 0o700
    assert _mode(database) == 0o600


def test_entry_budget_refuses_oversized_mount_tree(tmp_path: Path, monkeypatch) -> None:
    """Kills the unbounded-walk mutant: more entries than the declared limit is refused."""
    cache = tmp_path / "cache"
    cache.mkdir()
    for index in range(3):
        (cache / f"file-{index}").write_bytes(b"x")
    monkeypatch.setattr(egress_health, "BIND_MOUNT_ENTRY_LIMIT", 2)
    with pytest.raises(RuntimeError) as caught:
        prepare_bind_mounts(tmp_path)
    assert "exceeds 2 entries" in str(caught.value)
