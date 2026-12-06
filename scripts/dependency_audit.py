"""Prove the audit sees the whole lock; every verdict is a content marker, never an exit code.

pip-audit exits non-zero for advisories AND a dead feed, so the marker separates clean,
advisories, feed-unavailable, report-incomplete, closure-truncated and bad export input.
"""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path

from tests._walk_primitives import read_file_text

CLEAN = "dependency-audit: clean"
ADVISORIES = "dependency-audit: advisories-found"
FEED_UNAVAILABLE = "dependency-audit: advisory-feed-unavailable"
REPORT_INCOMPLETE = "dependency-audit: report-incomplete"
CLOSURE_TRUNCATED = "dependency-audit: closure-truncated"
CLOSURE_EMPTY = "dependency-audit: closure-empty"

#: Sources marking a lock entry as one of this workspace's own projects, not a dependency.
WORKSPACE_SOURCES = frozenset({"editable", "virtual"})

_EXTRAS = re.compile(r"\[[^\]]*\]$")


#: One exported requirement: the name pip-audit audits, its version, and the marker it carries.
Requirement = tuple[str, str, str]


def read_text(path: Path) -> str:
    """The module's single read door: every file this gate judges is read through here.

    Delegates to the sanctioned door: ``Path.read_text`` is a detected raw-FS traversal
    site, and a single known path is a read, not the directory traversal that gate targets.
    """
    return read_file_text(path)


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
    body = line.split(" --hash=", 1)[0].strip()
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


def locked_names(lock_text: str) -> set[str]:
    """The lock's distribution names, minus the workspace's own editable/virtual projects."""
    data = tomllib.loads(lock_text)
    packages = data.get("package")
    if not isinstance(packages, list) or not packages:
        raise ValueError("uv.lock declares no [[package]] entries")
    names: set[str] = set()
    for package in packages:
        if not isinstance(package, dict):
            raise ValueError(f"uv.lock package entry is not a table: {package!r}")
        name = package.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"uv.lock package entry declares no name: {package!r}")
        if package_source(package) not in WORKSPACE_SOURCES:
            names.add(name.lower())
    return names


def package_source(package: dict[str, object]) -> str:
    """The single key naming where a lock entry came from; ``""`` when it declares none."""
    source = package.get("source")
    if not isinstance(source, dict) or not source:
        return ""
    return str(next(iter(source)))


def truncation(locked: set[str], exported: set[str]) -> list[str]:
    """Locked distributions the export never emitted; empty means the closure is whole."""
    return sorted(locked - exported)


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
        audited[name.lower()] = [record for record in vulns if isinstance(record, dict)]
    return audited


def _strings(value: object) -> list[str]:
    """The string members of a JSON array, ignoring anything else."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def advisory_lines(audited: dict[str, list[dict[str, object]]], versions: dict[str, str]) -> list[str]:
    """One line per advisory naming the package, its version, the id and the published fix."""
    lines: list[str] = []
    for name in sorted(versions):
        for record in audited.get(name, []):
            fixes = ", ".join(_strings(record.get("fix_versions"))) or "no published fix"
            lines.append(f"{name}=={versions[name]}: {record.get('id')} (fixed in {fixes})")
    return lines


def verdict(locked: set[str], found: list[Requirement], report_text: str | None) -> tuple[str, list[str]]:
    """The content marker plus its evidence, judged in the order a bad closure would hide."""
    if not locked:
        return CLOSURE_EMPTY, ["uv.lock declares no dependencies, so no audit covers anything"]
    exported = {name for name, _version, _marker in found}
    missing = truncation(locked, exported)
    if missing:
        return CLOSURE_TRUNCATED, [
            f"{len(missing)} of {len(locked)} locked distributions are absent from the export: "
            f"{', '.join(missing)}",
            "the export must resolve every extra the lock carries (`uv export --all-extras`)",
        ]
    if report_text is None:
        return FEED_UNAVAILABLE, ["pip-audit wrote no report: the advisory feed was unreachable"]
    audited = audited_vulnerabilities(report_text)
    if audited is None:
        return FEED_UNAVAILABLE, ["pip-audit's report is missing or malformed: no verdict exists"]
    unaccounted = sorted(exported - set(audited) - marker_excluded(found))
    if unaccounted:
        return REPORT_INCOMPLETE, [
            f"the report accounts for {len(exported) - len(unaccounted)} of {len(exported)} exported "
            f"packages; missing without a platform marker: {', '.join(unaccounted)}",
        ]
    versions = {name: version for name, version, _marker in found}
    lines = advisory_lines(audited, versions)
    if lines:
        return ADVISORIES, [f"{len(lines)} advisories inside the audited closure", *lines]
    return CLEAN, [f"0 advisories across {len(versions)} exported packages"]


def _report_text(path: Path | None) -> str | None:
    """The report's bytes, or None when pip-audit left no file to judge."""
    if path is None or not path.is_file():
        return None
    return read_text(path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=Path("uv.lock"), help="the frozen lock")
    parser.add_argument("--export", type=Path, required=True, help="uv's requirements export")
    parser.add_argument("--report", type=Path, default=None, help="pip-audit's JSON report")
    parser.add_argument("command", choices=("audit",), help="the only verb this gate has")
    args = parser.parse_args(argv)
    found = requirements(read_text(args.export))
    locked = locked_names(read_text(args.lock))
    marker, lines = verdict(locked, found, _report_text(args.report))
    print(marker)
    for line in lines:
        print(f"  {line}")
    return 0 if marker == CLEAN else 1


if __name__ == "__main__":
    raise SystemExit(main())
