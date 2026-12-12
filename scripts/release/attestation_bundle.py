"""Name a build attestation bundle for its release and attach it.

A ``file#label`` upload keeps the generated file's own name, so the bundle is
copied to ``<tag>.intoto.jsonl``: that suffix is what Signed-Releases reads.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from scripts.release._common import _gh_release_upload, _release_credentials, _require_env
from utils.paths import REPO_ROOT


def bundle_name(tag: str) -> str:
    """The release asset name for one tag's attestation bundle."""
    return f"{tag}.intoto.jsonl"


def stage_bundle(tag: str, source: Path, destination: Path) -> Path:
    """Copy the generated bundle to its release asset name, refusing an empty one."""
    if not source.is_file():
        print(f"no attestation bundle at {source}", file=sys.stderr)
        sys.exit(3)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    if destination.stat().st_size == 0:
        print(f"the attestation bundle at {source} is empty", file=sys.stderr)
        sys.exit(3)
    return destination


def main() -> int:
    tag, gh_token = _release_credentials()
    source = Path(_require_env("BUNDLE"))
    staged = stage_bundle(tag, source, REPO_ROOT / "dist" / bundle_name(tag))
    _gh_release_upload(tag, gh_token, [str(staged)], "Attestation upload failed")
    print(f"Attestation attached to release tag: {tag} ({os.path.basename(staged)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
