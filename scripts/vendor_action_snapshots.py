"""Vendor pinned action manifest input snapshots.

Each pinned step is checked against its vendored manifest; the weekly job re-fetches
and fails on mismatch, and the vendored set is pruned to exactly the live pin set.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

from scripts.pin_verify import (
    SNAPSHOT_SUBDIR,
    _gh_value,
    action_subpath,
    pinned_sites,
    prune_orphan_snapshots,
    snapshot_path,
)

SNAPSHOT_ROOT = SNAPSHOT_SUBDIR
MANIFEST_NAMES = ("action.yaml", "action.yml")


def subpath(action: str) -> str:
    return action_subpath(action)


def _manifest_at(action: str, sha: str) -> tuple[str, str] | None:
    """Manifest at a pinned ref, or None.

    `owner/repo@sha` resolves at the repo root; `owner/repo/sub@sha` under
    `<sub>/`. Most specific matching sub-path wins.
    """
    parts = action.split("/")
    repo = "/".join(parts[:2])
    subs = parts[2:]
    prefixes = ["", *(f"{sub}/" for sub in subs)]
    # Most specific sub-path first so a composite sub-action's own manifest wins
    # over the repo root manifest (e.g. init/action.yml before root action.yml).
    prefixes = sorted(prefixes, key=len, reverse=True)
    tree = _gh_value(f"repos/{repo}/git/trees/{sha}?recursive=1")
    if not isinstance(tree, dict):
        return None
    entries = tree.get("tree")
    if not isinstance(entries, list):
        return None

    best: tuple[int, str, str] | None = None  # (prefix_len, path, blob_sha)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path", ""))
        if entry.get("type") != "blob":
            continue
        # Pick the most specific (longest) matching prefix so a composite
        # sub-action's own manifest wins over the repo root manifest.
        for prefix in prefixes:
            if path.startswith(prefix):
                name = path[len(prefix) :]
                if name in MANIFEST_NAMES:
                    plen = len(prefix)
                    if best is None or plen > best[0]:
                        best = (plen, path, str(entry.get("sha", "")))
                break
    if best is None:
        return None
    _plen, path, blob_sha = best
    blob = _gh_value(f"repos/{repo}/git/blobs/{blob_sha}")
    if isinstance(blob, dict) and blob.get("content"):
        return path, base64.b64decode(blob["content"]).decode("utf-8")
    return None


def _inputs_from_manifest(text: str) -> dict[str, dict[str, object]]:
    import yaml

    document = yaml.safe_load(text)
    if not isinstance(document, dict):
        return {}
    inputs = document.get("inputs")
    return inputs if isinstance(inputs, dict) else {}


def _vendored_path(action: str, sha: str) -> Path:
    return snapshot_path(action, sha)


def _prune_unreferenced() -> list[str]:
    """Delete every snapshot no live pin references; return the deleted paths."""
    return prune_orphan_snapshots()


def main() -> int:
    errors: list[str] = []
    written: list[Path] = []
    seen: set[tuple[str, str]] = set()

    for name, sha in pinned_sites():
        key = (name, sha)
        if key in seen:
            continue
        seen.add(key)
        try:
            found = _manifest_at(name, sha)
        except Exception as exc:  # network / gh failure is a hard error here
            errors.append(f"{name}@{sha}: manifest fetch failed: {exc}")
            continue
        if found is None:
            errors.append(f"{name}@{sha}: no action.yaml/action.yml manifest found")
            continue
        manifest_path, text = found
        inputs = _inputs_from_manifest(text)
        snap = {
            "dependency": name,
            "sha": sha,
            "manifest": manifest_path,
            "inputs": inputs,
        }
        dest = _vendored_path(name, sha)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(snap, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(dest)

    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1

    pruned = _prune_unreferenced()
    print(f"vendored {len(written)} snapshots under {SNAPSHOT_ROOT}")
    for relative in pruned:
        print(f"pruned orphan snapshot {relative}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
