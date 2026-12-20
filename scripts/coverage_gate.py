"""Coverage floors read the measured data; they never re-run the suite.

The CI coverage job combines the uploaded data. This door refuses absent or
stale data and evaluates the global floor from coverage-floors.json.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import coverage

from scripts.git_files import tracked_paths
from tests.invariants._coverage_floors import OVERALL_FLOOR
from utils.paths import REPO_ROOT, member_src_roots, own_code_roots

DATA_FILE = ".coverage"


def newest_tracked_mtime() -> float | None:
    """Newest mtime among tracked files; the data must be at least this new."""
    tracked = tracked_paths()
    if not tracked:
        return None
    newest = 0.0
    for relative in tracked:
        try:
            newest = max(newest, (REPO_ROOT / relative).stat().st_mtime)
        except OSError:
            continue
    return newest


def staleness_reason(data: Path, newest_tracked: float | None) -> str | None:
    """Why the measurement cannot speak for the current tree, or None when it can."""
    if newest_tracked is not None and data.stat().st_mtime < newest_tracked:
        return "a tracked file is newer than the measurement"
    return None


def measured_total(cov: coverage.Coverage) -> float:
    """Overall statement coverage percent for the floored package surface only."""
    omit = [f"{root}/*" for root in own_code_roots()]
    return cov.report(file=io.StringIO(), ignore_errors=True, omit=omit)


def incomplete_members(cov: coverage.Coverage) -> list[str]:
    """Members with no measured file: the data cannot speak for the whole surface."""
    measured = tuple(cov.get_data().measured_files())
    missing: list[str] = []
    for root in member_src_roots():
        absolute = str(root)
        try:
            relative = str(root.relative_to(REPO_ROOT))
        except ValueError:
            relative = absolute
        if not any(str(path).startswith((absolute, relative)) for path in measured):
            missing.append(root.parent.name)
    return missing


def main() -> int:
    """Refuse missing or stale data, then evaluate the overall floor."""
    data = REPO_ROOT / DATA_FILE
    if not data.exists():
        print(
            f"coverage gate: {DATA_FILE} is missing; the CI coverage job combines it before this door "
            "runs (locally, run the suite with --cov first)",
            file=sys.stderr,
        )
        return 1
    reason = staleness_reason(data, newest_tracked_mtime())
    if reason is not None:
        print(
            f"coverage gate: refusing stale coverage data ({reason}); re-run the measurement",
            file=sys.stderr,
        )
        return 1
    cov = coverage.Coverage(config_file=True)
    cov.load()
    incomplete = incomplete_members(cov)
    if incomplete:
        print(
            "coverage gate: measurement incomplete "
            f"(no data for {', '.join(incomplete)}); re-run the measurement",
            file=sys.stderr,
        )
        return 1
    total = measured_total(cov)
    if total < OVERALL_FLOOR:
        print(f"coverage gate: total {total:.2f}% is below the {OVERALL_FLOOR:g}% floor", file=sys.stderr)
        return 1
    print(f"coverage gate: total {total:.2f}% clears the {OVERALL_FLOOR:g}% floor")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
