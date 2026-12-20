"""Own-code diff coverage: changed utils/scripts lines must be measured and executed."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

import coverage

from scripts.git_files import run_git
from utils.paths import REPO_ROOT, own_code_roots

DATA_FILE = ".coverage"
DEFAULT_BASE = "origin/main"


def changed_lines(diff_text: str) -> dict[str, set[int]]:
    """Added or modified new-file line numbers per changed Python path."""
    changed: dict[str, set[int]] = {}
    current: str | None = None
    line_number = 0
    for raw in diff_text.splitlines():
        if raw.startswith("+++ b/"):
            path = raw[len("+++ b/") :]
            current = path if path.endswith(".py") else None
            if current is not None:
                changed.setdefault(current, set())
            continue
        if raw.startswith("+++ "):
            current = None
            continue
        if raw.startswith("--- "):
            continue
        if raw.startswith("@@ "):
            if current is None:
                continue
            plus = next((token for token in raw.split(" ") if token.startswith("+")), "")
            start_text, _, _count = plus[1:].partition(",")
            line_number = int(start_text) if start_text else 0
            continue
        if current is None:
            continue
        if raw.startswith("+"):
            changed[current].add(line_number)
            line_number += 1
        elif raw.startswith(" "):
            line_number += 1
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
    measured = {_normalized(path, root): path for path in cov.get_data().measured_files()}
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
    commit = answer.decode("utf-8").strip()
    return commit or None


def _own_code_diff(base_commit: str, roots: tuple[str, ...], root: Path) -> str | None:
    answer = run_git("diff", "--unified=0", "--no-color", base_commit, "HEAD", "--", *roots, root=root)
    return None if answer is None else answer.decode("utf-8")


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
    diff_text = _own_code_diff(base_commit, roots, root)
    if diff_text is None:
        print("own-diff coverage: git diff failed for the own-code roots", file=sys.stderr)
        return 1
    changed = changed_lines(diff_text)
    data_file = Path(args.coverage_file) if args.coverage_file is not None else root / args.data
    if not data_file.is_file():
        print(f"own-diff coverage: coverage data is missing at {data_file}", file=sys.stderr)
        return 1
    cov = coverage.Coverage(config_file=False, data_file=str(data_file))
    cov.load()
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
