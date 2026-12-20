"""The derived live-source walk the retired-vocabulary scans share.

Both scans read every discovered import root, so the walk, its scan-hole report
and the live-document roster live here rather than in a test module."""

from __future__ import annotations

import pathlib
from collections.abc import Mapping

from tests._walk_primitives import discovered_files, import_roots
from tests.chokepoint_paths import REPO_ROOT

# An explicit roster, not a derived walk: the historical performance review and the
# legacy changelog name the retired libraries on purpose, so only live docs are scanned.
ACTIVE_DOCS = (
    "README.md",
    "SECURITY.md",
    "docs/RELEASE.md",
    "docs/architecture-governance.md",
    "docs/references/crawlutron-agent-contract.md",
    "docs/references/crawlutron-manual-test-plan.md",
    "docs/module-graph.md",
)
NOTICE_SOURCE = "NOTICE"


def read_tracked_text(root: pathlib.Path, relative: str) -> str:
    """Read one tracked file under ``root`` through the shared filesystem door."""
    path = root / relative
    found = discovered_files(path.parent, path.name, include_content=True)
    assert isinstance(found, Mapping), f"{relative}: document is missing"
    assert path in found, f"{relative}: document is missing"
    return found[path]


def read_doc(relative: str) -> str:
    """Read a tracked doc through the shared filesystem door."""
    return read_tracked_text(REPO_ROOT, relative)


def repo_relative(path: pathlib.Path) -> str:
    """One discovered file as the repo-relative spelling an offender prints."""
    return path.relative_to(REPO_ROOT).as_posix()


def derived_source_files() -> dict[pathlib.Path, str]:
    """Every discovered python file under each derived import root, keyed by path."""
    files: dict[pathlib.Path, str] = {}
    for root in import_roots():
        files.update(discovered_files(REPO_ROOT / root, "*.py", include_content=True))
    return files


def scan_hole_offenders(roots: tuple[str, ...], files: dict[pathlib.Path, str], contract: str) -> list[str]:
    """Two distinct holes: a root whose files went unread, and a root with nothing to scan."""
    offenders: list[str] = []
    for root in roots:
        base = REPO_ROOT / root
        if any(base in path.parents for path in files):
            continue
        shipped = discovered_files(base, "*.py")
        if shipped:
            offenders.append(f"{root}: ships {len(shipped)} python file(s) the {contract} scan never read")
        else:
            offenders.append(f"{root}: import root ships no python file, so the {contract} scan is vacuous")
    return offenders


def imitate_live_sources(base: pathlib.Path, root: str, body: str) -> pathlib.Path:
    """A throwaway tree holding every pinned file and one derived import root."""
    for relative in (NOTICE_SOURCE, *ACTIVE_DOCS):
        (base / relative).parent.mkdir(parents=True, exist_ok=True)
        (base / relative).write_text("clean\n", encoding="utf-8")
    planted = base / root / "module.py"
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(body, encoding="utf-8")
    return planted
