"""Emit the manifest-derived PyPI release roster as JSON.

Root project plus every ``[tool.uv.workspace].members`` package, each carrying
its declared name, version, and directory.
"""

from __future__ import annotations

import argparse
import json
import os

# Add scripts directory to path for absolute imports
import sys

from utils.paths import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts"))
from scripts.release._common import (
    released,
    roster,
    selected_component,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--released", action="store_true", help="only packages tagged at HEAD")
    parser.add_argument(
        "--selected",
        action="store_true",
        help="the single component this event selects for side effects",
    )
    arguments = parser.parse_args()
    if arguments.selected:
        entries = released(tag=os.environ.get("RELEASE_TAG") or None)
        chosen = selected_component(entries, os.environ.get("RELEASE_TAG") or None)
        print(chosen["name"] if chosen else "")
        return
    entries = released(tag=os.environ.get("RELEASE_TAG") or None) if arguments.released else roster()
    print(json.dumps(entries, indent=2))


if __name__ == "__main__":
    main()
