from __future__ import annotations

import argparse
import ast
import json
import subprocess
import tempfile
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import cast

from scripts.executables import require_repo_tool
from scripts.walk_primitives import read_file_text
from tests._support._jscpd_report_types import JscpdDuplicate, JscpdLocation, JscpdReport
from utils.paths import REPO_ROOT, package_roots, scan_roots

SERVICE_ROOT = REPO_ROOT
CONFIG_PATH = SERVICE_ROOT / ".jscpd.json"
PRECOMMIT_CONFIG_PATH = SERVICE_ROOT / ".pre-commit-config.yaml"

# A clone's location: repo-relative path and the line range jscpd reported.
LocationKey = tuple[str, int, int]


# Both sides of a clone, sorted so the pair has one representation.
LocationPair = tuple[LocationKey, LocationKey]


#: How a scan root name maps to a real root; a module attribute so tests can
#: name a root without creating a file there.
_IS_FILE: Callable[[Path], bool] = Path.is_file


# Cross-tree label: keyed by its own label rather than the first side's tree, so
# a sanctioned within-tree entry cannot absorb a cross-tree clone.
CROSS_TREE = "cross"


# One jscpd invocation per root: attribution requires one scan per root. Derived from
# the uv members and the scan surface (#8510/#858), never a literal tuple.
_MEMBER_ROOTS = package_roots()
_SURFACE = set(scan_roots())
TREE_ROOTS = {
    # The uv members are the production package dirs; the sweep surface minus the
    # members is the test/scripts surface.
    "production": _MEMBER_ROOTS,
    "test": tuple(sorted(_SURFACE - set(_MEMBER_ROOTS))),
}


# `.jscpd.json` decides which files this gate never sees; one added glob hides a clone.
# The gate holds this table, so each suppressed glob carries its reason and a pinned minimum.
PROFILE_PATHS = {"all": tuple(root for roots in TREE_ROOTS.values() for root in roots)}

#: Captured corpora, not code. A recorded page shares markup with another by nature, so
#: deduplicating it would falsify the fixture. The blanket ``tests/**`` row is gone (#2302).
FIXTURE_CORPUS_GLOBS = (
    "tests/fixtures/**/*.html",
    "tests/fixtures/**/*.json",
    "tests/fixtures/**/*.txt",
)

#: glob -> (reason, least sources it must hide). Each pin is a floor under a measured
#: count (2026-12-12, floor 2/30); a pin above the tree's real count reds as stale scope.
IGNORE_RULES: dict[str, tuple[str, int]] = {
    "**/__pycache__/**": ("build artifacts, not source", 0),
    "**/.pytest_cache/**": ("pytest cache, not source", 0),
    "**/node_modules/**": ("vendored third-party tree, not source", 0),
    "**/.git/**": ("git metadata, not source", 0),
    "**/packages/core/src/crawlutron/storage/migrations/**": ("generated DDL snapshots", 25),
    "tests/fixtures/**/*.html": ("captured pages share markup, not source", 0),
    "tests/fixtures/**/*.json": ("captured payloads, not source", 0),
    "tests/fixtures/**/*.txt": ("captured bodies, not source", 0),
}

SANCTIONED_IGNORE_GLOBS = tuple(IGNORE_RULES)


def declared_hiding_rules() -> tuple[tuple[str, str, int], ...]:
    """The rows that suppress declared source, each with a pinned source minimum."""
    return tuple((glob, reason, minimum) for glob, (reason, minimum) in IGNORE_RULES.items() if minimum > 0)


def _reject_source_masking(ignore: list[str]) -> None:
    """A glob that hides source is never a sanctioned exception.

    Checked independently of the sanctioned list so widening the list cannot itself
    hide a clone: this gate's ignore may skip caches and vendored trees, nothing else.
    """
    for glob in ignore:
        if glob.rstrip("/").endswith(".py") or "*.py" in glob:
            raise ValueError(f"jscpd ignore glob would hide Python source: {glob!r}")
        if not glob.strip("*./"):
            raise ValueError(f"jscpd ignore glob would hide the whole tree: {glob!r}")


def _validate_scan_config(path: Path) -> None:
    """Fail closed unless ``.jscpd.json`` holds only the sanctioned ``ignore`` key.

    Checked before jscpd runs -- a config validated after the scan can no longer
    see what it hid; extra keys (``maxLines``, ``minTokens``...) pass straight through as live.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path.name} must be an object")
    extra = set(document) - {"ignore"}
    if extra:
        raise ValueError(f"{path.name} contains unknown keys: {sorted(extra)}")
    if not isinstance(document.get("ignore"), list):
        raise ValueError(f"{path.name} must have an ignore list")
    ignore = document["ignore"]
    if not all(isinstance(glob, str) and glob for glob in ignore):
        raise ValueError(f"{path.name} ignore entries must be non-empty strings")
    _reject_source_masking(ignore)
    if tuple(ignore) != SANCTIONED_IGNORE_GLOBS:
        added = sorted(set(ignore) - set(SANCTIONED_IGNORE_GLOBS))
        removed = sorted(set(SANCTIONED_IGNORE_GLOBS) - set(ignore))
        drift = "the rows are out of order" if not added and not removed else "the two tables differ"
        raise ValueError(
            f"{path.name} ignore list is not the sanctioned table "
            f"(added={added}, removed={removed}, so {drift}); one glob, one reason and one "
            f"pinned minimum live in scripts._jscpd_pair_resolution.IGNORE_RULES"
        )


def _location_pair(entries: list[LocationKey]) -> LocationPair:
    first, second = sorted(entries)
    return (first, second)


def _location_key(location: JscpdLocation) -> LocationKey:
    """A report side as a key; the coercions harden the boundary against a producer
    that strayed from the declared ints.
    """
    return (str(location["name"]), int(location["start"]), int(location["end"]))


def _scanned_roots(profile: str) -> tuple[str, ...]:
    return PROFILE_PATHS[profile]


def _resolve_roots(name: str, profile: str) -> tuple[str, ...]:
    """Which scan roots a multi-path report's name could belong to, resolved on disk.

    jscpd strips a root when handed several paths, but a one-segment root (``tests``)
    keeps its prefix; every root that could hold the name is returned, never one guessed.
    """

    def _holds(root: str) -> bool:
        if name == root or name.startswith(root + "/"):
            return _IS_FILE(SERVICE_ROOT / name)
        return _IS_FILE(SERVICE_ROOT / root / name)

    return tuple(root for root in _scanned_roots(profile) if _holds(root))


def _pair_id(duplicate: JscpdDuplicate, root: str) -> LocationPair:
    """Where jscpd says a clone is, in repository-relative terms: jscpd's ``name`` is
    root-relative, so the root is put back on -- otherwise ``models.py`` from ``app/``
    and ``tests/`` collapse into the same string.
    """
    return _location_pair(
        [_scoped(root, _location_key(duplicate[side])) for side in ("firstFile", "secondFile")]
    )


def _scoped(root: str, key: LocationKey) -> LocationKey:
    path = key[0]
    scoped = path if root == "." or path == root or path.startswith(root + "/") else f"{root}/{path}"
    return (scoped, key[1], key[2])


def jscpd_report(
    root: str,
    floor: tuple[int, int],
    *,
    threshold: int = 0,
    fail_on_empty: bool = False,
    paths: tuple[str, ...] = (),
    config: Path | None = None,
) -> JscpdReport | None:
    """Run jscpd over one root at one (lines, tokens) floor and parse the report -- the
    ONE place that knows how to invoke jscpd. ``paths`` scans several roots in one
    invocation (the only way to see a spanning clone); ``fail_on_empty`` refuses an empty result.
    """
    with tempfile.TemporaryDirectory(prefix="jscpd-gate-") as raw_output:
        output = Path(raw_output)
        command = [
            require_repo_tool(SERVICE_ROOT, "jscpd"),
            "--config",
            str(config or CONFIG_PATH),
            "-f",
            "python",
            "--min-lines",
            str(floor[0]),
            "--min-tokens",
            str(floor[1]),
            "--threshold",
            str(threshold),
            "--reporters",
            "json",
            "--output",
            str(output),
            # The root stays last: it is a positional, and every caller reads it
            # from the end.
            *(["--fail-on-empty"] if fail_on_empty else []),
            *(paths or (root,)),
        ]
        completed = subprocess.run(command, cwd=SERVICE_ROOT, capture_output=True, text=True, check=False)
        report_path = output / "jscpd-report.json"
        if report_path.is_file():
            # The parse boundary: json.loads returns Any, and the report's shape
            # is the contract jscpd_report_types declares.
            return cast(JscpdReport, json.loads(report_path.read_text(encoding="utf-8")))
        if completed.returncode not in (0, 1):
            raise OSError(f"jscpd failed on {root}: {completed.stdout}{completed.stderr}".strip())
        return None


def _whole_tree_scan(floor: tuple[int, int], args: argparse.Namespace) -> JscpdReport:
    """Every root in ONE jscpd invocation; the single whole-repo report.

    A per-root scan would miss a pair spanning two roots; handing every root
    together sees them all, and ``_resolve_roots`` puts the roots back on.
    """
    report = jscpd_report(
        args.profile,
        floor,
        threshold=args.threshold,
        fail_on_empty=True,
        paths=_scanned_roots(args.profile),
    )
    if report is None:
        raise OSError("jscpd found no sources under the whole repository")
    return report


def _census_sources(floor: tuple[int, int], profile: str, ignore: list[str]) -> int:
    """The sources one invocation sees under ``ignore``: the scope measurement's one door."""
    with tempfile.TemporaryDirectory(prefix="jscpd-census-") as scratch:
        config = Path(scratch) / "jscpd.json"
        config.write_text(json.dumps({"ignore": ignore}), encoding="utf-8")
        report = jscpd_report(
            profile, floor, fail_on_empty=True, paths=_scanned_roots(profile), config=config
        )
    if report is None:
        raise OSError("jscpd found no sources under the declared scan scope")
    return int(report["statistics"]["total"]["sources"])


def require_declared_scope(
    verdict_sources: int,
    census_sources: int,
    measured: Mapping[str, int],
) -> None:
    """Refuse an ignore list that hides more than its declared rows account for.

    ``measured`` is a caller contract, checked by name: a row with no measurement
    would never have its pin read.
    """
    pinned = {glob for glob, _reason, _minimum in declared_hiding_rules()}
    unmeasured = sorted(pinned - set(measured))
    if unmeasured:
        raise ValueError(
            f"declared exemption {unmeasured[0]!r} was never measured, so its reason is untested"
        )
    attributed = sum(measured.values())
    unattributed = census_sources - verdict_sources - attributed
    if unattributed > 0:
        raise ValueError(
            f"{unattributed} source(s) are hidden by no single declared row: a glob outside the "
            f"table hides them, or two rows cover one region so each reveals only what the other "
            f"still hides, and this gate's scope is not what it claims"
        )
    if unattributed < 0:
        raise ValueError(
            f"the verdict scan counted {-unattributed} fewer source(s) than the census scans "
            f"with every sanctioned glob applied: per-row counts are disjoint, so the two scans "
            f"disagree about the tree and neither is trustworthy"
        )
    for glob, reason, minimum in declared_hiding_rules():
        hides = measured[glob]
        if hides >= minimum:
            continue
        raise ValueError(
            f"declared exemption {glob!r} hides {hides} source(s), below its pinned "
            f"minimum {minimum} (reason: {reason}); the row no longer suppresses what it "
            f"claims, so it is stale scope, not an exemption"
        )
    for glob, hides in measured.items():
        if glob not in IGNORE_RULES:
            raise ValueError(
                f"measured exemption {glob!r} has no row in IGNORE_RULES, so its reason is unreadable"
            )
        if glob in pinned or hides <= 0:
            continue
        reason, minimum = IGNORE_RULES[glob]
        raise ValueError(
            f"declared exemption {glob!r} hides {hides} source(s) while pinning a minimum of "
            f"{minimum} (reason: {reason}); a cache row that hides source is stale scope, not "
            f"an exemption"
        )


def measure_declared_scope(
    floor: tuple[int, int], profile: str, baseline: int, rows: tuple[str, ...]
) -> dict[str, int]:
    """What each named row hides: one scan per row, with only that glob dropped.

    ``baseline`` is the source count the caller's own sanctioned scan already measured.
    """
    return {
        glob: _census_sources(floor, profile, [kept for kept in SANCTIONED_IGNORE_GLOBS if kept != glob])
        - baseline
        for glob in rows
    }


def _unpinned_rows(pinned: Collection[str]) -> tuple[str, ...]:
    """The rows that pin no minimum: they hide caches and vendored trees, never source."""
    return tuple(glob for glob in IGNORE_RULES if glob not in set(pinned))


def scope_census(floor: tuple[int, int], profile: str, baseline: int) -> tuple[int, dict[str, int]]:
    """The ignore-free source count and what each row hides.

    One bulk scan decides whether any unpinned row hides source; only then are those
    rows swept one at a time, so a refusal can name the row that really does it.
    """
    census = _census_sources(floor, profile, [])
    pinned = tuple(glob for glob, _reason, _minimum in declared_hiding_rules())
    measured = measure_declared_scope(floor, profile, baseline, pinned)
    unpinned = _unpinned_rows(pinned)
    #: The bulk scan answers for the unpinned set as a whole: per-row counts are disjoint
    #: marginals, so a zero here proves no unpinned row hides source and the sweep can skip.
    without_unpinned = _census_sources(
        floor, profile, [kept for kept in SANCTIONED_IGNORE_GLOBS if kept not in unpinned]
    )
    if without_unpinned > baseline:
        measured.update(measure_declared_scope(floor, profile, baseline, unpinned))
    return census, measured


def _tree_of(duplicate: JscpdDuplicate, profile: str) -> str:
    """The owning tree of a pair, resolved via the filesystem: ''production'' when
    both sides live under production roots, ''test'' when under test roots, and
    the cross label when a pair spans the two.
    """
    trees = {
        tree
        for side in ("firstFile", "secondFile")
        for root in _resolve_roots(duplicate[side]["name"], profile)
        for tree, tree_roots in TREE_ROOTS.items()
        if root in tree_roots
    }
    if not trees:
        raise ValueError(
            f"jscpd reported a clone between {duplicate['firstFile']['name']!r} and "
            f"{duplicate['secondFile']['name']!r}, and at least one is under none of the "
            f"scanned roots {list(_scanned_roots(profile))}"
        )
    return trees.pop() if len(trees) == 1 else CROSS_TREE


def _pair_for(duplicate: JscpdDuplicate, profile: str) -> LocationPair:
    """A pair's repo-relative location. Same-root pairs reuse ``_pair_id``; a pair
    whose sides sit under different roots names each side's own root (``_cross_pair_id``).
    """
    first = _resolve_roots(duplicate["firstFile"]["name"], profile)
    second = _resolve_roots(duplicate["secondFile"]["name"], profile)
    if first == second and len(first) == 1:
        return _pair_id(duplicate, first[0])
    return _cross_pair_id(duplicate, profile)


def _cross_pair_id(duplicate: JscpdDuplicate, profile: str) -> LocationPair:
    """A cross-tree pair's location, each side re-prefixed by the root holding it.

    ``_scoped`` cannot be skipped: a multi-path name may have lost its root entirely.
    """
    sides = [
        [
            _scoped(
                root,
                (
                    str(duplicate[side]["name"]),
                    int(duplicate[side]["start"]),
                    int(duplicate[side]["end"]),
                ),
            )
            for root in _resolve_roots(duplicate[side]["name"], profile)
        ]
        for side in ("firstFile", "secondFile")
    ]
    return min(_location_pair([first, second]) for first in sides[0] for second in sides[1])


def _side_is_import_only(key: LocationKey) -> bool:
    """Whether one reported clone side lies wholly inside import statements."""
    path = SERVICE_ROOT / key[0]
    if not path.is_file():
        return False
    text = read_file_text(path)
    lines = text.splitlines()
    start, end = key[1], key[2]
    if start < 1 or end < start or end > len(lines):
        return False
    try:
        tree = ast.parse(text, filename=key[0])
    except SyntaxError as error:
        raise ValueError(f"cannot classify clone {key[0]}:{start}-{end}: {error}") from error
    import_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            import_lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt) or isinstance(node, ast.Import | ast.ImportFrom):
            continue
        node_end = node.end_lineno or node.lineno
        if node.lineno <= end and node_end >= start:
            return False
    ranged = range(start, end + 1)
    if not any(lineno in import_lines for lineno in ranged):
        return False
    return all(
        lineno in import_lines or not lines[lineno - 1].strip() or lines[lineno - 1].strip().startswith("#")
        for lineno in ranged
    )


def is_import_only(duplicate: JscpdDuplicate, profile: str) -> bool:
    """Whether BOTH sides of a reported clone consist only of import statements."""
    pair = _pair_for(duplicate, profile)
    first = _side_is_import_only(pair[0])
    second = _side_is_import_only(pair[1])
    return first and second
