"""Emit the released packages roster as compact GITHUB_OUTPUT and a one-line summary.

The roster resolves in-process from ``root``, so a test can point the emit path at a
scratch repository instead of inheriting whatever tags the live tree carries.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

from scripts.git_files import run_git
from scripts.release._common import _require_env, released, roster, selected_component
from utils.paths import REPO_ROOT

TAG_TREE_MISMATCH = "release tag does not point at HEAD: refusing to emit roster"


def _git_rev_parse(target: str, root: Path) -> str | None:
    """The commit a ref names in ``root``, or None when it cannot be resolved."""
    resolved = run_git("rev-parse", target, root=root)
    return resolved.decode().strip() if resolved is not None else None


def _roster_entries(root: Path, tag: str | None, release_tag: str | None) -> list[dict[str, str]]:
    """Released entries for an explicit tag; the whole roster only when the env is unset."""
    if release_tag is None:
        return roster(root)
    return released(root, tag)


def main(root: Path = REPO_ROOT) -> int:
    """Emit the roster outputs for the repository at ``root``."""
    release_tag = os.environ.get("RELEASE_TAG")
    tag = release_tag or None
    if release_tag:
        # A tag at another commit would publish a roster built from this tree.
        tagged = _git_rev_parse(f"{release_tag}^{{commit}}", root)
        head = _git_rev_parse("HEAD", root)
        if tagged is None or head is None or tagged != head:
            print(TAG_TREE_MISMATCH, file=sys.stderr)
            return 4

    try:
        entries = _roster_entries(root, tag, release_tag)
        selected_entry = selected_component(released(root, tag), tag)
    except (RuntimeError, OSError, tomllib.TOMLDecodeError, KeyError, UnicodeDecodeError) as error:
        # Known manifest/tag failures keep the documented exit-3 contract, and a manifest
        # or tag name that is not UTF-8 is one of them; anything else still crashes loudly.
        print(f"Roster resolution failed: {error}", file=sys.stderr)
        return 3

    github_output = _require_env("GITHUB_OUTPUT")
    selected_package = [selected_entry] if selected_entry else []
    root_entry = next((entry for entry in entries if entry["name"] == "crawlutron"), None)
    root_version = root_entry["version"] if root_entry else ""

    try:
        with open(github_output, "a", encoding="utf-8") as out:
            out.write(f"packages={json.dumps(entries, separators=(',', ':'))}\n")
            out.write(f"root_version={root_version}\n")
            out.write(f"selected={json.dumps(selected_package, separators=(',', ':'))}\n")
    except OSError as error:
        print(f"Failed to write GITHUB_OUTPUT: {error}", file=sys.stderr)
        return 2

    selected_str = selected_entry["name"] if selected_entry else "(none)"
    print(f"{len(entries)} package(s) tagged; root={root_version or 'not released'}; selected={selected_str}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
