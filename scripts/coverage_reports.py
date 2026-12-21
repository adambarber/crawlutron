"""Generate coverage reports from combined coverage data in ONE coverage process.

XML, HTML and Markdown for the repo and every member come from one loaded data set;
the old shape spawned an interpreter per format per surface (twenty-four processes).
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Generator
from pathlib import Path

import coverage

from scripts.release._common import roster
from utils.paths import REPO_ROOT


def anchored_path(path: str, root: Path) -> str:
    """Resolve a relative coverage path or glob pattern against root."""
    candidate = Path(path)
    return candidate.as_posix() if candidate.is_absolute() else (root / candidate).as_posix()


def anchored_measured_files(cov: coverage.Coverage, root: Path) -> tuple[str, ...]:
    """Every measured file path resolved against root for root-anchored analysis."""
    return tuple(anchored_path(path, root) for path in sorted(cov.get_data().measured_files()))


@contextlib.contextmanager
def loaded_coverage(root: Path, data_file: Path) -> Generator[coverage.Coverage, None, None]:
    """Load coverage data with relative paths anchored at root, never the caller CWD."""
    with contextlib.chdir(root):
        cov = coverage.Coverage(config_file=str(root / "pyproject.toml"), data_file=str(data_file))
        cov.load()
    yield cov


def _include_patterns() -> dict[str, str]:
    """Map package name -> include pattern for coverage filtering."""
    patterns = {}
    # Root project
    patterns["crawlutron"] = "packages/*/src"
    # Members
    for entry in roster():
        name = entry["name"]
        path = entry["path"]
        if name and path != ".":
            patterns[name] = f"{path}/src"
    return patterns


def _measurement() -> coverage.Coverage:
    """Load the combined data once; every format and surface reads this object."""
    cov = coverage.Coverage(
        config_file=str(REPO_ROOT / "pyproject.toml"),
        data_file=str(REPO_ROOT / ".coverage"),
    )
    cov.load()
    return cov


def _write_reports(cov: coverage.Coverage, out_dir: Path, include: str | None) -> None:
    """Write XML, HTML and Markdown for one surface from the loaded data."""
    out_dir.mkdir(parents=True, exist_ok=True)
    patterns = None if include is None else [f"{include}/*"]
    cov.xml_report(outfile=str(out_dir / "coverage.xml"), ignore_errors=True, include=patterns)
    cov.html_report(directory=str(out_dir / "html"), ignore_errors=True, include=patterns)
    with (out_dir / "coverage.md").open("w", encoding="utf-8") as handle:
        cov.report(file=handle, ignore_errors=True, include=patterns, output_format="markdown")


def main() -> int:
    coverage_file = REPO_ROOT / ".coverage"
    if not coverage_file.exists():
        print(f"ERROR: Coverage data file not found at {coverage_file}", file=sys.stderr)
        return 1

    reports_dir = REPO_ROOT / "coverage_reports"
    cov = _measurement()

    _write_reports(cov, reports_dir, None)
    for package_name, include_pattern in _include_patterns().items():
        _write_reports(cov, reports_dir / package_name, include_pattern)

    print(f"Coverage reports written to {reports_dir.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
