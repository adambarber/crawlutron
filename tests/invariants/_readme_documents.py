"""Every tracked README, read on each call, so a planted edit is seen by both gates."""

from __future__ import annotations

from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

#: Derived, never hand-listed: a new README is covered the moment git tracks it.
README_GLOB = "*README.md"


def readme_texts() -> dict[str, str]:
    """Every tracked README's text, keyed by repo-relative posix path."""
    found = discovered_files(REPO_ROOT, README_GLOB, include_content=True)
    return {path.relative_to(REPO_ROOT).as_posix(): text for path, text in found.items()}
