"""The vendored action-snapshot set: one path derivation and one set comparison.

`pin_verify` owns the pin facts and passes them in; this module owns every
question about the snapshot files.
"""

from __future__ import annotations

from pathlib import Path

from scripts.pin_grammar import action_subpath, dependency_name
from utils.paths import REPO_ROOT, json_files_under

ROOT = REPO_ROOT
SNAPSHOT_SUBDIR = Path(".github") / "action-snapshots"


def snapshot_path(action: str, sha: str, root: Path | None = None) -> Path:
    """The one snapshot path derivation, shared by the vendorer and the input gate."""
    owner, _, repo = dependency_name(action).partition("/")
    sub = action_subpath(action)
    tag = f"{sub}@{sha}".replace("/", "__") if sub else f"@{sha}"
    return (root if root is not None else ROOT) / SNAPSHOT_SUBDIR / owner / repo / f"{tag}.json"


def committed_set(root: Path) -> set[str]:
    """Every vendored snapshot on disk under ``root``, as root-relative POSIX paths."""
    snapshot_root = root / SNAPSHOT_SUBDIR
    return {path.relative_to(root).as_posix() for path in json_files_under(snapshot_root)}


def verify_set(pinned: set[str], committed: set[str]) -> list[str]:
    """The committed snapshot set EQUALS the live pin set: no orphan, no missing."""
    errors = [
        f"{path}: missing vendored snapshot for a live pin; run scripts.vendor_action_snapshots"
        for path in sorted(pinned - committed)
    ]
    errors.extend(
        f"{path}: orphan vendored snapshot no live pin references" for path in sorted(committed - pinned)
    )
    return errors


def prune(root: Path, retired: list[str]) -> list[str]:
    """Delete each root-relative snapshot path, tolerating one already gone."""
    for relative in retired:
        (root / relative).unlink(missing_ok=True)
    return retired


def prune_orphans(root: Path, pinned: set[str]) -> list[str]:
    """Delete every vendored snapshot no live pin references; return their paths."""
    return prune(root, sorted(committed_set(root) - pinned))


def prune_retired(root: Path, changes: dict[str, tuple[str, str, str, str]]) -> list[str]:
    """Delete the snapshots whose pin moved; the vendorer writes the replacements."""
    retired = [
        snapshot_path(name, old_sha, root).relative_to(root).as_posix()
        for name, (_v, old_sha, _new_v, _new_sha) in changes.items()
    ]
    return prune(root, retired)
