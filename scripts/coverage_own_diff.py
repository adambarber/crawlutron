"""Own-code diff coverage: changed utils/scripts lines must be measured and executed."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

import coverage

from scripts.coverage_reports import anchored_path, loaded_coverage
from scripts.git_diff import DiffLineKind, DiffParseError, decode_diff_output, parse_unified_diff
from scripts.git_files import run_git
from utils.paths import REPO_ROOT, own_code_roots

DATA_FILE = ".coverage"
DEFAULT_BASE = "origin/main"


def changed_lines(diff_text: str) -> dict[str, set[int]]:
    """Added new-file line numbers per surviving changed Python path."""
    changed: dict[str, set[int]] = {}
    raw_lines = diff_text.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines.pop()
    for diff_file in parse_unified_diff(raw_lines):
        if diff_file.new_path is None or not diff_file.new_path.endswith(".py"):
            continue
        lines = changed.setdefault(diff_file.new_path, set())
        for hunk in diff_file.hunks:
            new_line = hunk.new_start
            for diff_line in hunk.lines:
                if diff_line.kind is DiffLineKind.ADDED:
                    lines.add(new_line)
                if diff_line.kind is not DiffLineKind.DELETED:
                    new_line += 1
    return changed


def _normalized(path: str, root: Path) -> str:
    candidate = Path(path)
    if not candidate.is_absolute():
        return PurePosixPath(path).as_posix()
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return candidate.as_posix()


def own_diff_breaches(
    cov: coverage.Coverage, changed: Mapping[str, set[int]], root: Path = REPO_ROOT
) -> tuple[list[str], int]:
    """Every unmeasured touched file and every changed line not executed, plus changed count."""
    measured = {
        _normalized(path, root): anchored_path(path, root) for path in cov.get_data().measured_files()
    }
    breaches: list[str] = []
    changed_total = 0
    for path in sorted(changed):
        lines = changed[path]
        changed_total += len(lines)
        original = measured.get(path)
        if original is None:
            breaches.append(f"{path}: touched own-code file is outside the coverage scope")
            continue
        missing = set(cov.analysis2(original)[3])
        for line in sorted(lines & missing):
            breaches.append(f"{path}:{line}: changed line is not executed")
    return breaches, changed_total


def _base_commit(base: str, root: Path) -> str | None:
    resolved = base
    if not resolved or set(resolved) == {"0"}:
        resolved = DEFAULT_BASE
    answer = run_git("merge-base", "HEAD", resolved, root=root)
    if answer is None:
        return None
    try:
        commit = answer.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    return commit or None


def _own_code_diff(base_commit: str, roots: tuple[str, ...], root: Path) -> bytes | None:
    answer = run_git(
        "-c",
        "core.quotePath=false",
        "diff",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base_commit,
        "HEAD",
        "--",
        *roots,
        root=root,
    )
    return answer


def main(argv: Sequence[str] | None = None) -> int:
    """Refuse any touched utils/scripts Python file with an unmeasured or uncovered changed line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=DEFAULT_BASE, help="base ref or commit sha")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    parser.add_argument("--data", default=DATA_FILE, help="coverage data file under the root")
    parser.add_argument("--coverage-file", default=None, help="explicit coverage data path override")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    base_commit = _base_commit(args.base, root)
    if base_commit is None:
        print(f"own-diff coverage: cannot resolve base ref {args.base!r}", file=sys.stderr)
        return 1
    roots = own_code_roots(root)
    diff_raw = _own_code_diff(base_commit, roots, root)
    if diff_raw is None:
        print("own-diff coverage: git diff failed for the own-code roots", file=sys.stderr)
        return 1
    try:
        changed = changed_lines(decode_diff_output(diff_raw))
    except DiffParseError as error:
        print(f"own-diff coverage: malformed git diff: {error}", file=sys.stderr)
        return 1
    data_file = (
        Path(args.coverage_file).expanduser().resolve()
        if args.coverage_file is not None
        else root / args.data
    )
    if not data_file.is_file():
        print(f"own-diff coverage: coverage data is missing at {data_file}", file=sys.stderr)
        return 1
    with loaded_coverage(root, data_file) as cov:
        breaches, changed_total = own_diff_breaches(cov, changed, root)
    for breach in breaches:
        print(f"own-diff coverage: {breach}", file=sys.stderr)
    if breaches:
        return 1
    print(
        f"own-diff coverage: {len(changed)} touched own-code file(s), "
        f"{changed_total} changed line(s), 0 uncovered"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
