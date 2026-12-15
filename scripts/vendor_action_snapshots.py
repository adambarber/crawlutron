"""Vendor pinned action manifest input snapshots.

A 404, a rate limit and a repository shipping no manifest are three named outcomes
with three exit codes; drift is reported here and decided by the caller's ``git diff``.
"""

from __future__ import annotations

import base64
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import yaml

from scripts.pin_verify import (
    SNAPSHOT_SUBDIR,
    pinned_sites,
    prune_orphan_snapshots,
    snapshot_path,
)
from scripts.upstream_pins import UpstreamError, gh_api
from scripts.walk_primitives import read_file_text
from utils.upstream_failures import UNAVAILABLE

SNAPSHOT_ROOT = SNAPSHOT_SUBDIR
MANIFEST_NAMES = ("action.yaml", "action.yml")

EXIT_OK = 0
EXIT_FETCH_FAILED = 2
EXIT_MANIFEST_MISSING = 3


def _tree(action: str, sha: str) -> list[object]:
    """The pinned ref's recursive tree entries; a failed fetch raises UpstreamError."""
    repo = "/".join(action.split("/")[:2])
    tree = gh_api(f"repos/{repo}/git/trees/{sha}?recursive=1")
    entries = tree.get("tree") if isinstance(tree, dict) else None
    if not isinstance(entries, list):
        raise UpstreamError(UNAVAILABLE, f"the tree response for {action}@{sha} carried no entry list")
    return entries


def _manifest_path(action: str, entries: Sequence[object]) -> tuple[str, str] | None:
    """The most specific manifest path and blob sha under the action's sub-path, or None."""
    prefixes = sorted(["", *(f"{sub}/" for sub in action.split("/")[2:])], key=len, reverse=True)
    best: tuple[int, str, str] | None = None
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "blob":
            continue
        path = str(entry.get("path", ""))
        for prefix in prefixes:
            if path.startswith(prefix) and path[len(prefix) :] in MANIFEST_NAMES:
                if best is None or len(prefix) > best[0]:
                    best = (len(prefix), path, str(entry.get("sha", "")))
                break
    return None if best is None else (best[1], best[2])


def _manifest_text(action: str, sha: str, path: str, blob_sha: str) -> str:
    """One manifest blob decoded; a payload with no content is a failed fetch."""
    repo = "/".join(action.split("/")[:2])
    blob = gh_api(f"repos/{repo}/git/blobs/{blob_sha}")
    content = blob.get("content") if isinstance(blob, dict) else None
    if not isinstance(content, str) or not content:
        raise UpstreamError(UNAVAILABLE, f"blob {blob_sha} for {path} carried no content")
    try:
        return base64.b64decode(content).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise UpstreamError(UNAVAILABLE, f"blob {blob_sha} for {path} is not base64 text: {exc}") from None


def _manifest_at(action: str, sha: str) -> tuple[str, str] | None:
    """Manifest at a pinned ref, or None when the fetched tree carries none."""
    entries = _tree(action, sha)
    found = _manifest_path(action, entries)
    if found is None:
        return None
    path, blob_sha = found
    return path, _manifest_text(action, sha, path, blob_sha)


def _inputs_from_manifest(text: str) -> dict[str, object]:
    """The manifest's declared input table, or an empty one when it declares none."""
    document = yaml.safe_load(text)
    inputs = document.get("inputs") if isinstance(document, dict) else None
    return inputs if isinstance(inputs, dict) else {}


def _snapshot_body(name: str, sha: str, manifest_path: str, inputs: dict[str, object]) -> str:
    """The vendored snapshot's exact bytes: stable key order, one trailing newline."""
    snap = {"dependency": name, "sha": sha, "manifest": manifest_path, "inputs": inputs}
    return json.dumps(snap, indent=2, sort_keys=True) + "\n"


def _pending(name: str, sha: str) -> tuple[Path, str] | None:
    """The vendored path and body for one pin; None when its tree carries no manifest."""
    found = _manifest_at(name, sha)
    if found is None:
        return None
    manifest_path, text = found
    return snapshot_path(name, sha), _snapshot_body(name, sha, manifest_path, _inputs_from_manifest(text))


def _collect() -> tuple[list[tuple[Path, str, str]], list[UpstreamError], list[str]]:
    """Walk the roster once: pending snapshots, fetch failures, pins with no manifest."""
    pending: list[tuple[Path, str, str]] = []
    failures: list[UpstreamError] = []
    missing: list[str] = []
    for name, sha in dict.fromkeys(pinned_sites()):
        try:
            item = _pending(name, sha)
        except UpstreamError as failure:
            failures.append(UpstreamError(failure.kind, f"{name}@{sha}: {failure.detail}"))
            continue
        if item is None:
            missing.append(f"{name}@{sha}")
        else:
            pending.append((*item, f"{name}@{sha}"))
    return pending, failures, missing


def _report(pending: list[tuple[Path, str, str]], failures: list[UpstreamError], missing: list[str]) -> int:
    """Print one line per non-successful pin, then the roster's own exit code."""
    for failure in failures:
        print(f"fetch {failure}", file=sys.stderr)
    for pin in missing:
        print(f"no-manifest: {pin}: the fetched tree carries no action.yaml/action.yml", file=sys.stderr)
    if failures or missing:
        return EXIT_FETCH_FAILED if failures else EXIT_MANIFEST_MISSING
    drifted: list[str] = []
    for dest, body, pin in pending:
        if dest.is_file() and read_file_text(dest) != body:
            drifted.append(pin)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
    print(f"vendored {len(pending)} snapshots under {SNAPSHOT_ROOT}")
    for pin in drifted:
        print(f"drifted: {pin}: the pinned manifest differs from its vendored snapshot")
    for relative in prune_orphan_snapshots():
        print(f"pruned orphan snapshot {relative}")
    return EXIT_OK


def main() -> int:
    return _report(*_collect())


if __name__ == "__main__":
    raise SystemExit(main())
