"""Prove the audit sees the whole lock; every verdict is a content marker, never an exit code.

pip-audit exits non-zero for advisories AND a dead feed, so the marker separates clean,
advisories, feed-unavailable, report-incomplete, closure-drift, truncation and bad input.
"""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from pathlib import Path

CLEAN = "dependency-audit: clean"
ADVISORIES = "dependency-audit: advisories-found"
FEED_UNAVAILABLE = "dependency-audit: advisory-feed-unavailable"
REPORT_INCOMPLETE = "dependency-audit: report-incomplete"
CLOSURE_TRUNCATED = "dependency-audit: closure-truncated"
CLOSURE_DRIFT = "dependency-audit: closure-drift"
CLOSURE_EMPTY = "dependency-audit: closure-empty"
INPUT_REFUSED = "dependency-audit: input-refused"

#: orjson 3.13.0 is the newest release and already carries these, with no fix published.
ADMIT_EXPIRY = date(2027, 1, 31)
#: (name, version, advisory id) admitted until ADMIT_EXPIRY; any other tuple reports.
ADMITTED_ADVISORIES = frozenset(
    {
        ("orjson", "3.13.0", "PYSEC-2026-4403"),
        ("orjson", "3.13.0", "PYSEC-2026-4404"),
        ("orjson", "3.13.0", "PYSEC-2026-4405"),
        ("orjson", "3.13.0", "PYSEC-2026-4406"),
    }
)

#: Sources marking a lock entry as one of this workspace's own projects, not a dependency.
WORKSPACE_SOURCES = frozenset({"editable", "virtual"})

_EXTRAS = re.compile(r"\[[^\]]*\]$")
_HASH_MARK = " --hash="

#: One exported requirement: the name pip-audit audits, its version, and the marker it carries.
Requirement = tuple[str, str, str]


def read_text(path: Path) -> str:
    """The module's single read door: every file this gate judges is read through here.

    ``tests/invariants/test_path_chokepoint.py`` admits this one ``(file, function)`` as the
    sanctioned raw ``open`` site; scripts gain a tree-wide door with #2010, not a tests import.
    """
    with path.open(encoding="utf-8") as handle:
        return handle.read()


def _logical_lines(text: str) -> list[str]:
    """The non-comment lines, a trailing backslash joining its continuation."""
    lines: list[str] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            if pending:
                lines.append(pending)
                pending = ""
            continue
        if line.endswith("\\"):
            pending += line[:-1].strip() + " "
            continue
        lines.append(pending + line)
        pending = ""
    if pending:
        lines.append(pending)
    return lines


def _pinned(line: str) -> tuple[str, str, str] | None:
    """``(name, version, marker)`` from one pinned line, or None for a direct reference."""
    body = line.split(_HASH_MARK, 1)[0].strip()
    name_version, _, marker = body.partition(";")
    name, separator, version = name_version.partition("==")
    if not separator:
        return None
    return _EXTRAS.sub("", name.strip()).lower(), version.strip(), marker.strip()


def requirements(text: str) -> list[Requirement]:
    """Every pinned requirement in an exported file; hashes, comments and blanks are skipped."""
    found: list[Requirement] = []
    for line in _logical_lines(text):
        pinned = _pinned(line)
        if pinned is None:
            raise ValueError(f"unpinned requirement the audit would silently skip: {line!r}")
        found.append(pinned)
    return found


def unhashed(text: str) -> list[str]:
    """Requirement lines carrying no hash: a hand-written list, never a frozen export."""
    return [line for line in _logical_lines(text) if _HASH_MARK not in line]


def locked_distributions(lock_text: str) -> dict[str, str]:
    """The lock's distribution name -> version, minus the workspace's own editable projects."""
    data = tomllib.loads(lock_text)
    packages = data.get("package")
    if not isinstance(packages, list) or not packages:
        raise ValueError("uv.lock declares no [[package]] entries")
    pinned: dict[str, str] = {}
    for package in packages:
        if not isinstance(package, dict):
            raise ValueError(f"uv.lock package entry is not a table: {package!r}")
        name = package.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"uv.lock package entry declares no name: {package!r}")
        if package_source(package) in WORKSPACE_SOURCES:
            continue
        version = package.get("version")
        if not isinstance(version, str) or not version:
            raise ValueError(f"uv.lock entry {name!r} declares no version to compare against")
        pinned[name.lower()] = version
    return pinned


def package_source(package: dict[str, object]) -> str:
    """The single key naming where a lock entry came from; ``""`` when it declares none."""
    source = package.get("source")
    if not isinstance(source, dict) or not source:
        return ""
    return str(next(iter(source)))


def truncation(locked: Mapping[str, str], found: Iterable[Requirement]) -> list[str]:
    """Locked distributions the export never emitted; empty means every locked name is present."""
    return sorted(set(locked) - {name for name, _version, _marker in found})


def version_drift(locked: Mapping[str, str], found: Iterable[Requirement]) -> list[str]:
    """Where the export and the lock disagree in EITHER direction, closure included.

    An exported name the lock never pins is a distribution nobody reviewed, so ``None`` is drift.
    """
    exported: dict[str, str] = {}
    drifted: list[str] = []
    for name, version, _marker in found:
        seen = exported.get(name)
        if seen is None:
            exported[name] = version
        elif seen != version:
            drifted.append(f"{name}: the export pins both {seen} and {version}")
    for name in sorted(exported):
        pinned = locked.get(name)
        if pinned is None:
            drifted.append(f"{name}: exported, but the lock pins no such distribution")
        elif pinned != exported[name]:
            drifted.append(f"{name}: lock {pinned} != export {exported[name]}")
    return drifted


def marker_excluded(found: Iterable[Requirement]) -> set[str]:
    """Exported names whose environment marker is why pip-audit never audited them."""
    return {name for name, _version, marker in found if marker}


def audited_vulnerabilities(report_text: str) -> dict[str, list[dict[str, object]]] | None:
    """Name -> its advisories from pip-audit's JSON report; None when no usable report exists."""
    try:
        document = json.loads(report_text)
    except ValueError:
        return None
    if not isinstance(document, dict):
        return None
    dependencies = document.get("dependencies")
    if not isinstance(dependencies, list):
        return None
    audited: dict[str, list[dict[str, object]]] = {}
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            return None
        name = dependency.get("name")
        vulns = dependency.get("vulns")
        if not isinstance(name, str) or not name or not isinstance(vulns, list):
            return None
        if not all(isinstance(record, dict) for record in vulns):
            return None
        audited[name.lower()] = vulns
    return audited


def _strings(value: object) -> list[str]:
    """The string members of a JSON array, ignoring anything else."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


type _Audited = dict[str, list[dict[str, object]]]


type _Row = tuple[str, str, str, str, frozenset[str]]


def _advisory_rows(audited: _Audited, versions: dict[str, str]) -> list[_Row]:
    """(name, version, id, fix text, id ∪ aliases) per advisory, in advisory_lines' order."""
    rows: list[_Row] = []
    for name in sorted(versions):
        for record in audited.get(name, []):
            fixes = ", ".join(_strings(record.get("fix_versions"))) or "no published fix"
            advisory_id = str(record.get("id"))
            ids = frozenset({advisory_id, *_strings(record.get("aliases"))})
            rows.append((name, versions[name], advisory_id, fixes, ids))
    return rows


def advisory_lines(audited: _Audited, versions: dict[str, str]) -> list[str]:
    """One line per advisory naming the package, its version, the id and the published fix."""
    return [
        f"{name}=={version}: {advisory_id} (fixed in {fixes})"
        for name, version, advisory_id, fixes, _ids in _advisory_rows(audited, versions)
    ]


def _admitted(row: _Row, today: date) -> bool:
    """An admit covers its (name, version, id) tuple — primary id or any alias — until expiry."""
    return _admit_matches(row) and today <= ADMIT_EXPIRY


def _admit_matches(row: _Row) -> bool:
    """True when any id the record carries (primary or alias) is an admitted tuple."""
    return any((row[0], row[1], advisory_id) in ADMITTED_ADVISORIES for advisory_id in row[4])


def verdict(
    locked: Mapping[str, str],
    found: list[Requirement],
    report_text: str | None,
    today: date | None = None,
) -> tuple[str, list[str]]:
    """The content marker plus its evidence, judged in the order a bad closure would hide."""
    if today is None:
        today = date.today()
    if not locked:
        return CLOSURE_EMPTY, ["uv.lock declares no dependencies, so no audit covers anything"]
    missing = truncation(locked, found)
    if missing:
        return CLOSURE_TRUNCATED, [
            f"{len(missing)} of {len(locked)} locked distributions are absent from the export: "
            f"{', '.join(missing)}",
            "the export must resolve every extra the lock carries (`uv export --all-extras`)",
        ]
    drift = version_drift(locked, found)
    if drift:
        return CLOSURE_DRIFT, [
            "the export does not carry the versions the lock pins:",
            *drift,
        ]
    if report_text is None:
        return FEED_UNAVAILABLE, ["pip-audit wrote no report: the advisory feed was unreachable"]
    audited = audited_vulnerabilities(report_text)
    if audited is None:
        return FEED_UNAVAILABLE, ["pip-audit's report is missing or malformed: no verdict exists"]
    exported = {name for name, _version, _marker in found}
    unaccounted = sorted(exported - set(audited) - marker_excluded(found))
    if unaccounted:
        return REPORT_INCOMPLETE, [
            f"the report accounts for {len(exported) - len(unaccounted)} of {len(exported)} exported "
            f"packages; missing without a platform marker: {', '.join(unaccounted)}",
        ]
    versions = {name: version for name, version, _marker in found}
    rows = _advisory_rows(audited, versions)
    admitted = [row for row in rows if _admitted(row, today)]
    reported = [row for row in rows if not _admitted(row, today)]
    notes: list[str] = []
    if admitted:
        ids = ", ".join(row[2] for row in admitted)
        notes.append(f"{len(admitted)} admitted advisories until {ADMIT_EXPIRY.isoformat()}: {ids}")
    expired = [row for row in reported if _admit_matches(row)]
    if expired:
        notes.append(f"admit expired {ADMIT_EXPIRY.isoformat()}: revisit orjson")
    if reported:
        lines = [f"{row[0]}=={row[1]}: {row[2]} (fixed in {row[3]})" for row in reported]
        return ADVISORIES, [f"{len(lines)} advisories inside the audited closure", *lines, *notes]
    return CLEAN, [f"0 advisories across {len(versions)} exported packages", *notes]


def _report_text(path: Path | None) -> str | None:
    """The report's bytes, or None when pip-audit left no file to judge."""
    if path is None or not path.is_file():
        return None
    return read_text(path)


def _refusal(evidence: str) -> int:
    """A refused input names itself and its evidence; it never borrows the feed's marker."""
    print(INPUT_REFUSED)
    print(f"  {evidence}")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=Path("uv.lock"), help="the frozen lock")
    parser.add_argument("--export", type=Path, required=True, help="uv's requirements export")
    parser.add_argument("--report", type=Path, default=None, help="pip-audit's JSON report")
    parser.add_argument("command", choices=("audit",), help="the only verb this gate has")
    args = parser.parse_args(argv)
    text = read_text(args.export)
    try:
        found = requirements(text)
        locked = locked_distributions(read_text(args.lock))
    except ValueError as refusal:
        return _refusal(f"{refusal} (judged from {args.export.name} / {args.lock.name})")
    hashless = unhashed(text)
    if hashless:
        return _refusal(
            f"{len(hashless)} requirement lines carry no hash, so this is not the frozen export; "
            f"first: {hashless[0]!r}"
        )
    marker, lines = verdict(locked, found, _report_text(args.report))
    print(marker)
    for line in lines:
        print(f"  {line}")
    return 0 if marker == CLEAN else 1


if __name__ == "__main__":
    raise SystemExit(main())
