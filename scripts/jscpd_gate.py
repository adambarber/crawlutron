"""A duplication gate that reports every duplicate at the floor and fails on any.

Every glob that keeps a file out of the scan is a declared row: it carries its reason
and the least source count it must hide, and the gate prints the rows it applied.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter

import yaml

from scripts import _jscpd_pair_resolution as resolver
from scripts import _jscpd_ratchet as ratchet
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
    hooks = [
        hook
        for repo_hooks in document.get("repos", ())
        for hook in repo_hooks.get("hooks", ())
        if hook.get("id") == "jscpd"
    ]
    if len(hooks) != 1:
        raise ValueError(f"expected exactly one jscpd hook to read a floor from, found {len(hooks)}")
    entry = hooks[0]["entry"]
    numbers = {}
    for flag in ("min-lines", "min-tokens", "threshold"):
        match = re.search(rf"--{flag}\s+(\S+)", entry)
        if match is None:
            raise ValueError(f"the jscpd hook entry declares no --{flag}, so the floor is unreadable")
        numbers[flag] = match.group(1)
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


def _load_ledger() -> dict[str, int]:
    """The accepted residual, read through one patchable door so a stub can own it."""
    return ratchet.load_ledger()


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
    """Name every clone the ledger does not declare, and every entry gone stale.

    0 means the accounting holds; 1 means a clone arrived or an entry stopped
    reproducing, and the ledger may only ever fall.
    """
    ledger = _load_ledger()
    declared = sum(ledger.values())
    if declared > ratchet.RATCHET_CEILING:
        print(
            f"jscpd {profile}: the ratchet ledger declares {declared} clone(s), above "
            f"its {ratchet.RATCHET_CEILING} ceiling; the ledger may only fall",
            file=sys.stderr,
        )
        return 1
    allowance = Counter(ledger)
    undeclared = 0
    for duplicate in duplicates:
        pair = resolver._pair_for(duplicate, profile)
        key = ratchet.clone_key(pair[0][0], pair[1][0], str(duplicate.get("fragment", "")))
        if allowance[key] > 0:
            allowance[key] -= 1
            continue
        undeclared += 1
        print(
            f"jscpd {profile}: [{resolver._tree_of(duplicate, profile)}] duplicate: {pair}",
            file=sys.stderr,
        )
    stale = {key: count for key, count in allowance.items() if count > 0}
    for key, count in sorted(stale.items()):
        print(
            f"jscpd {profile}: ratchet entry no longer reproduces ({count}): {key}; "
            f"delete the entry so the ledger keeps falling",
            file=sys.stderr,
        )
    return 1 if undeclared or stale else 0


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

    duplicates = report["duplicates"]
    duplicated_lines = int(statistics["duplicatedLines"])
    total_lines = int(statistics.get("lines", 0))
    percentage = 100 * duplicated_lines / total_lines if total_lines else 0.0
    # The ledger is read on every run: an entry that stopped reproducing is a finding.
    if _score_duplicates(duplicates, args.profile):
        return 1

    if not duplicates and percentage > args.threshold:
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
        f"jscpd {args.profile}: 0 undeclared pairs at {floor[0]} lines/{floor[1]} tokens, "
        f"{len(duplicates)} declared residual clone(s) within the {ratchet.RATCHET_CEILING} "
        f"ceiling, {duplicated_lines} duplicated lines of {total_lines} ({sources} sources)"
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
