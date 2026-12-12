"""Describe a re-attested release honestly, and write its subject checksums.

A backfill reads assets a release already published, so a provenance predicate
claiming this run built them would be false; the claim states what happened.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from scripts.release._common import _require_env
from utils.paths import file_bytes, files_matching

#: The predicate type dereferences to the schema this repository keeps for it.
PREDICATE_TYPE = (
    "https://raw.githubusercontent.com/adambarber/crawlutron/main"
    "/.github/attestation/release-publication-v1.schema.json"
)

#: One sentence stating the whole claim; the field exists so a verifier need not infer it.
CLAIM = "these asset digests were read from the named release by the named run; nothing was rebuilt"


def _digest(path: Path) -> str:
    """The sha256 of one asset's bytes."""
    return hashlib.sha256(file_bytes(path)).hexdigest()


def assets_in(directory: Path) -> dict[str, str]:
    """Every regular file in the download directory, name to sha256, in name order."""
    if not directory.is_dir():
        print(f"no asset directory at {directory}", file=sys.stderr)
        sys.exit(3)
    files = [path for path in files_matching(directory, "*") if path.is_file()]
    if not files:
        print(f"the release carries no assets to attest ({directory})", file=sys.stderr)
        sys.exit(3)
    return {path.name: _digest(path) for path in files}


def checksum_text(assets: dict[str, str]) -> str:
    """The subject checksums, in the coreutils form ``actions/attest`` parses."""
    return "".join(f"{digest}  {name}\n" for name, digest in sorted(assets.items()))


def predicate(
    *, tag: str, repository: str, assets: dict[str, str], run: str, commit: str, workflow: str
) -> dict[str, object]:
    """The attestation predicate: what was read, from where, by which run."""
    return {
        "claim": CLAIM,
        "release": tag,
        "releaseUrl": f"https://github.com/{repository}/releases/tag/{tag}",
        "assets": [{"name": name, "sha256": digest} for name, digest in sorted(assets.items())],
        "attestedBy": {
            "workflow": workflow,
            "run": run,
            "commit": commit,
            "at": datetime.now(UTC).isoformat(),
        },
    }


def main() -> int:
    tag = _require_env("TAG")
    directory = Path(_require_env("ASSETS"))
    destination = Path(_require_env("OUT"))
    repository = os.environ.get("GITHUB_REPOSITORY", "adambarber/crawlutron")
    run = os.environ.get("RUN_URL", "")
    if not run:
        print("RUN_URL is required so the predicate can name the attesting run", file=sys.stderr)
        return 2

    assets = assets_in(directory)
    (destination / "subjects.sha256").write_text(checksum_text(assets), encoding="utf-8")
    document = predicate(
        tag=tag,
        repository=repository,
        assets=assets,
        run=run,
        commit=os.environ.get("GITHUB_SHA", ""),
        workflow=os.environ.get("GITHUB_WORKFLOW", ""),
    )
    (destination / "predicate.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"{len(assets)} asset(s) described for {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
