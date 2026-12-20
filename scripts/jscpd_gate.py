"""A duplication gate that reports every duplicate at the floor and fails on any.

Every glob that keeps a file out of the scan is a declared row: it carries its reason
and the least source count it must hide, and the gate prints the rows it applied.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys

import yaml

from scripts import _jscpd_pair_resolution as resolver
from scripts.walk_primitives import discovered_files
from tests._support._jscpd_report_types import JscpdDuplicate

# Re-exports: the contract surface the gate's own suite reads off this module.
CONFIG_PATH = resolver.CONFIG_PATH
PRECOMMIT_CONFIG_PATH = resolver.PRECOMMIT_CONFIG_PATH
PROFILE_PATHS = resolver.PROFILE_PATHS
IGNORE_RULES = resolver.IGNORE_RULES
SANCTIONED_IGNORE_GLOBS = resolver.SANCTIONED_IGNORE_GLOBS
SERVICE_ROOT = resolver.SERVICE_ROOT
TREE_ROOTS = resolver.TREE_ROOTS
# jscpd_report is the ONE invocation of jscpd; the sweep feeds it a root and a
# floor and gets back the parsed report -- contract surface, not resolver detail.
jscpd_report = resolver.jscpd_report


def configured_floor() -> tuple[int, int, float]:
    """The floor the pre-commit hook actually runs at, read from the hook itself.

    ``.pre-commit-config.yaml`` is the threshold source; :func:`_require_configured_floor`
    refuses a laxer floor, so the gate cannot be a keystroke away from hiding clones.
    """
    document = yaml.safe_load(resolver.PRECOMMIT_CONFIG_PATH.read_text(encoding="utf-8"))
    repos = document.get("repos") if isinstance(document, dict) else ()
    hooks = [
        hook
        for repo_hooks in repos or ()
        if isinstance(repo_hooks, dict)
        for hook in (repo_hooks.get("hooks") or ())
        if isinstance(hook, dict) and hook.get("id") == "jscpd"
    ]
    if len(hooks) != 1:
        raise ValueError(f"expected exactly one jscpd hook to read a floor from, found {len(hooks)}")
    entry = hooks[0]["entry"]
    tokens = shlex.split(entry)
    numbers = {}
    for flag in ("min-lines", "min-tokens", "threshold"):
        spelling = f"--{flag}"
        value: str | None = None
        for index, token in enumerate(tokens):
            if token == spelling:
                if index + 1 >= len(tokens):
                    raise ValueError(
                        f"the jscpd hook entry declares no value for --{flag}, so the floor is unreadable"
                    )
                value = tokens[index + 1]
                break
            if token.startswith(spelling + "="):
                value = token[len(spelling) + 1 :]
                if not value:
                    raise ValueError(
                        f"the jscpd hook entry declares no value for --{flag}, so the floor is unreadable"
                    )
                break
        if value is None:
            raise ValueError(f"the jscpd hook entry declares no --{flag}, so the floor is unreadable")
        numbers[flag] = value
    return int(numbers["min-lines"]), int(numbers["min-tokens"]), float(numbers["threshold"])


def _require_configured_floor(args: argparse.Namespace) -> None:
    """Refuse a run whose thresholds are laxer than the hook's.

    Only laxer is rejected: scanning *stricter* is how a new floor gets measured
    before adoption -- that is the point of running the gate by hand -- so it is allowed.
    """
    min_lines, min_tokens, threshold = configured_floor()
    laxer = (args.min_lines > min_lines, args.min_tokens > min_tokens, args.threshold > threshold)
    if any(laxer):
        raise ValueError(
            f"scanning at ({args.min_lines} lines / {args.min_tokens} tokens / {args.threshold}%) is "
            f"laxer than the enforced floor ({min_lines} / {min_tokens} / {threshold}%) in "
            f"{resolver.PRECOMMIT_CONFIG_PATH.name}: a clean result would only mean the clone is "
            f"below the number asked for. Scan stricter to measure a candidate floor."
        )


__all__ = [
    "CONFIG_PATH",
    "IGNORE_RULES",
    "PRECOMMIT_CONFIG_PATH",
    "PROFILE_PATHS",
    "SANCTIONED_IGNORE_GLOBS",
    "SERVICE_ROOT",
    "TREE_ROOTS",
    "jscpd_report",
]

MIN_SOURCES = {"all": 200}


def _test_tree_source_count() -> int:
    """The test tree's Python files: the floor a scan of real scope must clear.

    jscpd counts a source only when it reaches the token floor, so this is a lower
    bound on coverage: a scan below it saw too little to be a clean answer.
    """
    return len(discovered_files(SERVICE_ROOT / "tests", "*.py"))


def _scan_shortfall(sources: int, profile: str) -> str | None:
    """Why a run analyzed too little to answer, or None when its scope is real."""
    if sources < MIN_SOURCES[profile]:
        return f"jscpd {profile}: analyzed only {sources} sources"
    test_tree = _test_tree_source_count()
    if sources < test_tree:
        return (
            f"jscpd {profile}: analyzed only {sources} sources, below the {test_tree} files "
            f"under tests/; the scan did not cover the test tree, so its zero would mean "
            f"the scan saw nothing, not that the tree is clean"
        )
    return None


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", choices=tuple(resolver.PROFILE_PATHS))
    parser.add_argument("--min-lines", type=int, required=True)
    parser.add_argument("--min-tokens", type=int, required=True)
    parser.add_argument("--threshold", type=float, required=True)
    return parser.parse_args()


def _footprint(duplicate: JscpdDuplicate) -> int:
    return min(
        int(duplicate["firstFile"]["end"]) - int(duplicate["firstFile"]["start"]) + 1,
        int(duplicate["secondFile"]["end"]) - int(duplicate["secondFile"]["start"]) + 1,
    )


def _score_duplicates(duplicates: list[JscpdDuplicate], profile: str) -> int:
    """Refuse every clone: the sealed gate allows zero duplicates and names each one.

    0 means no clone was reported; 1 means at least one clone arrived and is named with
    both files so the offender can be removed.
    """
    for duplicate in duplicates:
        pair = resolver._pair_for(duplicate, profile)
        print(
            f"jscpd {profile}: [{resolver._tree_of(duplicate, profile)}] duplicate: {pair}",
            file=sys.stderr,
        )
    return 1 if duplicates else 0


def _partition_duplicates(
    duplicates: list[JscpdDuplicate], profile: str
) -> tuple[list[JscpdDuplicate], list[JscpdDuplicate], int, int, int]:
    """Split reported clones into refused and import-only exempted sides."""
    refused: list[JscpdDuplicate] = []
    exempted: list[JscpdDuplicate] = []
    for duplicate in duplicates:
        if resolver.is_import_only(duplicate, profile):
            exempted.append(duplicate)
        else:
            refused.append(duplicate)
    raw_lines = sum(_footprint(duplicate) for duplicate in duplicates)
    refused_lines = sum(_footprint(duplicate) for duplicate in refused)
    exempt_lines = sum(_footprint(duplicate) for duplicate in exempted)
    for first, second in sorted(resolver._pair_for(duplicate, profile) for duplicate in exempted):
        print(
            f"jscpd {profile}: import-only duplicate exempted: "
            f"{first[0]}:{first[1]}-{first[2]} vs {second[0]}:{second[1]}-{second[2]}"
        )
    return refused, exempted, raw_lines, refused_lines, exempt_lines


def _run(args: argparse.Namespace) -> int:
    """One whole-repo jscpd invocation, scored as a gate."""
    resolver._validate_scan_config(resolver.CONFIG_PATH)
    _require_configured_floor(args)
    floor = (args.min_lines, args.min_tokens)
    report = resolver._whole_tree_scan(floor, args)
    statistics = report["statistics"]["total"]
    sources = int(statistics["sources"])
    shortfall = _scan_shortfall(sources, args.profile)
    if shortfall is not None:
        print(shortfall, file=sys.stderr)
        return 1
    raw_duplicates = list(report["duplicates"])
    refused_duplicates, exempted_duplicates, raw_lines, refused_lines, exempt_lines = _partition_duplicates(
        raw_duplicates, args.profile
    )
    total_lines = int(statistics.get("lines", 0))
    percentage = 100 * refused_lines / total_lines if total_lines else 0.0
    if _score_duplicates(refused_duplicates, args.profile):
        return 1

    if not refused_duplicates and percentage > args.threshold:
        print(
            f"jscpd {args.profile}: {percentage:.6f}% duplicated exceeds {args.threshold:.6f}%",
            file=sys.stderr,
        )
        return 1

    # Scope is proved only on a run that could otherwise pass; the rows print after
    # the proof, so a red run never announces scope it did not check.
    census, measured = resolver.scope_census(floor, args.profile, sources)
    try:
        resolver.require_declared_scope(sources, census, measured)
    except ValueError as refusal:
        print(f"jscpd {args.profile}: {refusal}", file=sys.stderr)
        return 1

    for glob, (reason, _minimum) in IGNORE_RULES.items():
        print(f"jscpd {args.profile}: declared exemption {glob} -- {reason}")

    print(
        f"jscpd {args.profile}: 0 clones allowed at {floor[0]} lines/{floor[1]} tokens, "
        f"{len(raw_duplicates)} raw duplicate(s), {len(refused_duplicates)} refused duplicate(s), "
        f"{len(exempted_duplicates)} import-only pair exempted ({exempt_lines} lines), "
        f"{raw_lines} raw duplicated lines, {refused_lines} refused duplicated lines of {total_lines} "
        f"({sources} sources)"
    )
    return 0


def main() -> int:
    try:
        return _run(_parse_args())
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(f"jscpd gate failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
