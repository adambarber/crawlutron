"""Bind-mount directories for the egress test stack: scratch-hosted and container-writable."""

from __future__ import annotations

import stat
from collections.abc import Mapping
from os import scandir
from pathlib import Path

from tests.chokepoint_paths import REPO_ROOT

#: The host directories docker-compose.yml bind-mounts over the image's own.
BIND_MOUNTS = ("cache", "logs")

#: Compose interpolation variables that relocate the bind mounts off the checkout.
COMPOSE_CACHE_DIR_ENV = "COMPOSE_CACHE_DIR"
COMPOSE_LOGS_DIR_ENV = "COMPOSE_LOGS_DIR"

#: Modes and entry budget for repairing bind-mount trees before container start.
BIND_MOUNT_DIR_MODE = 0o777
BIND_MOUNT_FILE_MODE = 0o666
#: 5x ContentCache's 10,000-entry default (test-support cap; production cap gate scans src only).
BIND_MOUNT_ENTRY_LIMIT = 50_000


def bind_mount_env(root: Path) -> dict[str, str]:
    """Compose interpolation env placing the app's cache/log bind mounts under root."""
    return {
        COMPOSE_CACHE_DIR_ENV: str(root / "cache"),
        COMPOSE_LOGS_DIR_ENV: str(root / "logs"),
    }


def _checkout_contains(root: Path) -> bool:
    """Whether root resolves to the checkout, using nearest existing ancestor same-file identity."""
    candidate = root.expanduser().resolve(strict=False)
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            return False
        candidate = parent
    while True:
        try:
            if candidate.samefile(REPO_ROOT):
                return True
        except OSError:
            pass
        parent = candidate.parent
        if parent == candidate:
            return False
        candidate = parent


def refuse_checkout_mount_root(root: Path) -> None:
    """Refuse bind mounts under the checkout: test runs must never write repo cache/logs."""
    if _checkout_contains(root):
        raise ValueError(f"egress bind mounts must live outside the checkout: {root}")


def stack_mount_env(root: Path, base: Mapping[str, str]) -> dict[str, str]:
    """Prepare scratch bind mounts and return compose env with an auto-allocated ingress port."""
    refuse_checkout_mount_root(root)
    prepare_bind_mounts(root)
    return {**base, "COMPOSE_HOST_PORT": "", **bind_mount_env(root)}


def _repair_bind_mount_entries(mount: Path) -> None:
    """Repair entry modes; skip symlinks and bound total entries (scandir streams)."""
    pending = [mount]
    seen = 0
    while pending:
        directory = pending.pop()
        try:
            with scandir(directory) as entries:
                for entry in entries:
                    seen += 1
                    if seen > BIND_MOUNT_ENTRY_LIMIT:
                        raise RuntimeError(f"bind mount {mount} exceeds {BIND_MOUNT_ENTRY_LIMIT} entries")
                    if entry.is_symlink():
                        continue
                    entry_path = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        entry_path.chmod(BIND_MOUNT_DIR_MODE)
                        pending.append(entry_path)
                    elif entry.is_file(follow_symlinks=False):
                        entry_path.chmod(BIND_MOUNT_FILE_MODE)
        except OSError as error:
            raise RuntimeError(
                f"bind mount {mount} cannot read {directory}: {type(error).__name__}"
            ) from error


def prepare_bind_mounts(root: Path) -> None:
    """Create and repair bind-mount trees: files 0666, dirs 0777.
    Symlink entries and symlink mount paths are skipped by contract.
    """
    for name in BIND_MOUNTS:
        mount = root / name
        try:
            info = mount.stat(follow_symlinks=False)
        except FileNotFoundError:
            mount.mkdir(parents=True, exist_ok=True)
            info = mount.stat(follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(f"bind mount path {mount} is not a directory")
        mount.chmod(BIND_MOUNT_DIR_MODE)
        _repair_bind_mount_entries(mount)
