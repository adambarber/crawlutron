"""Render SECURITY.md and every internal pin from the release manifest.
release-please bumps member versions but never the pins naming them (#2016).
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import workspace_package_dirs

_REPO_ROOT = REPO_ROOT
_MANIFEST = ".release-please-manifest.json"
_CONFIG = "release-please-config.json"
_BEGIN = "<!-- SUPPORTED_VERSIONS:BEGIN -->"
_END = "<!-- SUPPORTED_VERSIONS:END -->"
#: The one line --check prints per stale file; tests pin this string.
DRIFT_VERDICT = "release pins differ from the manifest-rendered files"


def _canonical(name: str) -> str:
    """The PEP 503 spelling two requirement names compare equal under."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _table(root: Path, filename: str) -> dict[str, object]:
    """One JSON table at ``root``, refusing a non-mapping document."""
    loaded: object = json.loads(read_file_text(root / filename))
    if not isinstance(loaded, dict):
        raise ValueError(f"{filename} is not a JSON object")
    return {str(key): value for key, value in loaded.items()}


def _workspace_paths(root: Path) -> frozenset[str]:
    """Every package path the root workspace manifest declares, root included."""
    return frozenset(workspace_package_dirs(root))


def member_versions(root: Path) -> dict[str, str]:
    """Canonical distribution name to manifest version, joined via the config."""
    manifest = _table(root, _MANIFEST)
    packages = _table(root, _CONFIG).get("packages")
    if not isinstance(packages, dict):
        raise ValueError(f"{_CONFIG} declares no packages table")
    entries = {str(path): entry for path, entry in packages.items()}
    workspace = _workspace_paths(root)
    if set(manifest) != workspace:
        raise ValueError(f"{_MANIFEST} does not name exactly the workspace members")
    if set(entries) != workspace:
        raise ValueError(f"{_CONFIG} does not name exactly the workspace members")
    versions: dict[str, str] = {}
    for path, version in manifest.items():
        entry = entries[path]
        name = entry.get("package-name") if isinstance(entry, dict) else None
        if not isinstance(version, str) or not isinstance(name, str):
            raise ValueError(f"{path} lacks a package-name or manifest version")
        versions[_canonical(name)] = version
    return versions


def _root_version(root: Path) -> str:
    """The manifest's root (``"."``) version, keying the SECURITY.md table."""
    version = _table(root, _MANIFEST).get(".")
    if not isinstance(version, str):
        raise ValueError("the manifest carries no root version")
    return version


def _manifest_paths(root: Path) -> tuple[Path, ...]:
    """Every workspace member's manifest whose internal pins this render owns, root first."""
    paths = []
    for rel in sorted(_workspace_paths(root)):
        paths.append(root / "pyproject.toml" if rel == "." else root / rel / "pyproject.toml")
    return tuple(paths)


def _pin_pattern(name: str) -> re.Pattern[str]:
    """One member's quoted ``>=``/``==`` pin, separator spellings included."""
    spelled = r"[-_.]".join(re.escape(part) for part in re.split(r"[-_.]+", name))
    quoted = rf"(?P<quote>['\"]){spelled}(?:\[[^\]]*\])?\s*(?:>=|==)\s*"
    return re.compile(rf"(?P<prefix>{quoted})(?P<version>[\w.!+*-]+)(?P=quote)")


def _version_tuple(version: str) -> tuple[int, ...]:
    """A dotted numeric version as ints, shaped like the gate parses it."""
    parts = version.split(".")
    if any(not part.isdigit() for part in parts):
        raise ValueError(f"not a numeric dotted version: {version!r}")
    return tuple(int(part) for part in (*parts, "0", "0")[:3])


def _requirement(text: str) -> tuple[str, str, str] | None:
    """Canonical name, operator and version of one ``>=``/``==`` spec, else None."""
    match = re.fullmatch(
        r"\s*([A-Za-z0-9._-]+)(?:\[[^\]]*\])?\s*(>=|==)\s*([\w.!+*-]+)(?:\s*;.*)?\s*",
        text,
    )
    if match is None:
        return None
    return _canonical(match.group(1)), match.group(2), match.group(3)


def _leading_name(text: str) -> str:
    """The canonical distribution name a requirement string opens with."""
    match = re.match(r"\s*([A-Za-z0-9._-]+)", text)
    return _canonical(match.group(1)) if match else ""


def _verify_manifest(text: str, versions: dict[str, str], label: str) -> int:
    """Refuse rendered internal pins that are unrenderable or mis-versioned."""
    project = tomllib.loads(text).get("project")
    dependencies = project.get("dependencies") if isinstance(project, dict) else None
    if not isinstance(dependencies, list):
        raise ValueError(f"{label} declares no project dependencies")
    seen = 0
    for dependency in dependencies:
        member = versions.get(_leading_name(str(dependency)))
        if member is None:
            continue
        parsed = _requirement(str(dependency))
        if parsed is None:
            raise ValueError(f"{label}: internal pin {dependency!r} is not a >=/== pin")
        if _version_tuple(parsed[2]) != _version_tuple(member):
            raise ValueError(f"{label}: internal pin {dependency!r} names {parsed[2]}, not {member}")
        seen += 1
    return seen


def _render_pins(text: str, versions: dict[str, str], label: str) -> tuple[str, int]:
    """Rewrite every internal pin in one manifest text to its member version."""
    rendered = text
    for name in sorted(versions, key=len, reverse=True):
        version = versions[name]
        rendered = _pin_pattern(name).sub(rf"\g<prefix>{version}\g<quote>", rendered)
    return rendered, _verify_manifest(rendered, versions, label)


def _release_line(version: str) -> str:
    """The ``major.minor`` line the SECURITY.md table is keyed on."""
    parts = version.split(".")
    if len(parts) < 2 or any(not part.isdigit() for part in parts[:2]):
        raise ValueError(f"root version has no major.minor line: {version!r}")
    return f"{parts[0]}.{parts[1]}"


def _render_security(text: str, line: str) -> str:
    """Replace the supported-versions block with the live release line's block."""
    lines = text.splitlines()
    if lines.count(_BEGIN) != 1 or lines.count(_END) != 1:
        raise ValueError("SECURITY.md must carry exactly one supported-versions block")
    start, end = lines.index(_BEGIN), lines.index(_END)
    if end < start:
        raise ValueError("SECURITY.md supported-versions block ends before it begins")
    block = [
        _BEGIN,
        "| Version | Supported     |",
        "|---------|---------------|",
        f"| {line}.x   | Yes (current) |",
        f"| < {line}   | No            |",
        _END,
    ]
    joined = "\n".join([*lines[:start], *block, *lines[end + 1 :]])
    return f"{joined}\n" if text.endswith("\n") else joined


def rendered_files(root: Path) -> dict[Path, str]:
    """Path to rendered text for SECURITY.md and every owned manifest."""
    versions = member_versions(root)
    rendered: dict[Path, str] = {}
    seen = 0
    for path in _manifest_paths(root):
        label = path.relative_to(root).as_posix()
        text, found = _render_pins(read_file_text(path), versions, label)
        rendered[path] = text
        seen += found
    security = root / "SECURITY.md"
    rendered[security] = _render_security(read_file_text(security), _release_line(_root_version(root)))
    if seen == 0:
        raise ValueError("no internal pins found; the render would be vacuous")
    return rendered


def check(root: Path) -> list[Path]:
    """Owned files whose committed bytes differ from their rendered text."""
    return [path for path, text in rendered_files(root).items() if read_file_text(path) != text]


def render(root: Path) -> list[Path]:
    """Write every owned file whose rendered text differs; return those paths."""
    written: list[Path] = []
    for path, text in rendered_files(root).items():
        if read_file_text(path) != text:
            path.write_text(text, encoding="utf-8")
            written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    """Render in place by default; ``--check`` only reports the stale files."""
    args = sys.argv[1:] if argv is None else argv
    if args == ["--check"]:
        stale = check(_REPO_ROOT)
        for path in stale:
            print(f"{DRIFT_VERDICT}: {path.relative_to(_REPO_ROOT).as_posix()}")
        return 1 if stale else 0
    if args:
        print("usage: python -m scripts.render_release_pins [--check]", file=sys.stderr)
        return 2
    render(_REPO_ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
