"""Render SECURITY.md, internal pins, and shared project metadata from the release manifest.
release-please bumps member versions but never the pins naming them (#2016); classifiers
and [project.urls] are copied from the root manifest into every member (#2395).
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT, workspace_package_dirs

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


_NONE, _BASIC, _LITERAL, _MULTI_BASIC, _MULTI_LITERAL = 0, 1, 2, 3, 4
_OTHER, _PROJECT, _PROJECT_URLS = 0, 1, 2
_Walker = tuple[int, bool, int]


def _scan_toml_line(line: str, state: _Walker) -> _Walker:
    """Advance the walker through one line, skipping comments and string contents."""
    string, escaped, depth = state
    index = 0
    while index < len(line):
        char = line[index]
        if string == _NONE:
            if char == "#":
                return string, escaped, depth
            if char in "\"'":
                triple = line.startswith(char * 3, index)
                if char == '"':
                    string = _MULTI_BASIC if triple else _BASIC
                else:
                    string = _MULTI_LITERAL if triple else _LITERAL
                index += 3 if triple else 1
            else:
                if char == "[":
                    depth += 1
                elif char == "]" and depth:
                    depth -= 1
                index += 1
            continue
        if string in (_MULTI_BASIC, _MULTI_LITERAL):
            closing = '"""' if string == _MULTI_BASIC else "'''"
            skip = string == _MULTI_BASIC and escaped
            escaped = string == _MULTI_BASIC and char == "\\" and not skip
            if not skip and line.startswith(closing, index):
                string = _NONE
                index += 3
            else:
                index += 1
            continue
        if string == _BASIC:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                string = _NONE
        elif char == "'":
            string = _NONE
        index += 1
    if string in (_BASIC, _LITERAL):
        string, escaped = _NONE, False
    return string, escaped, depth


def _unquote_segment(segment: str) -> str:
    """A bare or quoted TOML key segment without its quotes."""
    if len(segment) < 2 or segment[0] != segment[-1] or segment[0] not in ("'", '"'):
        return segment
    if segment[0] == "'":
        return segment[1:-1]
    try:
        data: object = tomllib.loads(f"{segment} = 0")
    except tomllib.TOMLDecodeError:
        return segment
    return next(iter(data)) if isinstance(data, dict) and data else segment


def _header_kind(raw: str) -> int | None:
    """Section identity of a table header line, or None for every other line."""
    stripped = raw.lstrip(" \t")
    if not stripped.startswith("["):
        return None
    if stripped.startswith("[["):
        return _OTHER
    parts: list[str] = []
    current: list[str] = []
    quote = ""
    index = 1
    while index < len(stripped):
        char = stripped[index]
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
            current.append(char)
        elif char == ".":
            parts.append(_unquote_segment("".join(current).strip()))
            current = []
        elif char == "]":
            break
        else:
            current.append(char)
        index += 1
    if index >= len(stripped):
        return None
    if stripped[index + 1 :].strip() and not stripped[index + 1 :].strip().startswith("#"):
        return None
    parts.append(_unquote_segment("".join(current).strip()))
    if parts == ["project"]:
        return _PROJECT
    return _PROJECT_URLS if parts == ["project", "urls"] else _OTHER


def _assignment_key(raw: str) -> str | None:
    """The key of a top-level TOML assignment line, or None when it is not one."""
    stripped = raw.lstrip(" \t")
    if not stripped or stripped[0] in "#[":
        return None
    head, separator, _rest = stripped.partition("=")
    if not separator:
        return None
    key = head.strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in ("'", '"'):
        key = _unquote_segment(key)
    return key or None


def _scan_value_span(lines: list[str], start: int, state: _Walker) -> tuple[int, _Walker]:
    """Scan an assignment and any continuation lines; return its end and new state."""
    state = _scan_toml_line(lines[start].rstrip("\r\n"), state)
    end = start
    while (state[0] != _NONE or state[2]) and end + 1 < len(lines):
        end += 1
        state = _scan_toml_line(lines[end].rstrip("\r\n"), state)
    return end, state


def _locate_metadata(lines: list[str]) -> tuple[int | None, tuple[int, int] | None, tuple[int, int] | None]:
    """Find [project], its classifiers block and the [project.urls] table."""
    project_header: int | None = None
    classifiers: tuple[int, int] | None = None
    urls: tuple[int, int] | None = None
    state: _Walker = (_NONE, False, 0)
    section = _OTHER
    index = 0
    while index < len(lines):
        raw = lines[index].rstrip("\r\n")
        if state[0] == _NONE and state[2] == 0:
            header = _header_kind(raw)
            if header is not None:
                if header == _PROJECT and project_header is None:
                    project_header = index
                if header == _PROJECT_URLS:
                    urls = (index, index)
                section = header
                state = _scan_toml_line(raw, state)
                index += 1
                continue
            key = _assignment_key(raw)
            if section == _PROJECT and key == "classifiers" and classifiers is None:
                end, state = _scan_value_span(lines, index, state)
                classifiers = (index, end)
                index = end + 1
                continue
            if section == _PROJECT_URLS and key is not None and urls is not None:
                end, state = _scan_value_span(lines, index, state)
                urls = (urls[0], end)
                index = end + 1
                continue
        state = _scan_toml_line(raw, state)
        index += 1
    return project_header, classifiers, urls


def _toml_string(value: str) -> str:
    """A canonical TOML basic string for one root metadata value."""
    pieces = ['"']
    for char in value:
        if char == "\\":
            pieces.append("\\\\")
        elif char == '"':
            pieces.append('\\"')
        elif char in "\n\r\t":
            pieces.append({"\n": "\\n", "\r": "\\r", "\t": "\\t"}[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            pieces.append(f"\\u{ord(char):04x}")
        else:
            pieces.append(char)
    pieces.append('"')
    return "".join(pieces)


def _parse_toml(text: str, label: str) -> object:
    """Parse TOML text, turning decode errors into a named ValueError."""
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{label}: not valid TOML: {error}") from error


def _root_metadata(root: Path) -> tuple[tuple[str, ...], dict[str, str]]:
    """Root project.classifiers and project.urls, refusing absent or wrongly typed fields."""
    parsed = _parse_toml(read_file_text(root / "pyproject.toml"), "root pyproject.toml")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("project"), dict):
        raise ValueError("root pyproject.toml declares no [project] table")
    project = parsed["project"]
    classifiers = project.get("classifiers")
    valid_classifiers = isinstance(classifiers, list) and bool(classifiers)
    if not valid_classifiers or not all(isinstance(item, str) and item for item in classifiers):
        raise ValueError("root pyproject.toml project.classifiers must be a non-empty list of strings")
    urls = project.get("urls")
    if not isinstance(urls, dict) or not urls:
        raise ValueError("root pyproject.toml project.urls must be a non-empty table of strings")
    if not all(
        isinstance(key, str) and key and isinstance(value, str) and value for key, value in urls.items()
    ):
        raise ValueError("root pyproject.toml project.urls must be a non-empty table of strings")
    return tuple(str(item) for item in classifiers), {str(key): str(value) for key, value in urls.items()}


def _render_metadata(text: str, classifiers: tuple[str, ...], urls: dict[str, str], label: str) -> str:
    """Render root classifiers and [project.urls] into one member manifest text."""
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    project_header, classifier_span, urls_span = _locate_metadata(lines)
    if project_header is None:
        raise ValueError(f"{label}: manifest declares no [project] table")
    classifier_block = [f"classifiers = [{newline}"]
    classifier_block.extend(f"    {_toml_string(item)},{newline}" for item in classifiers)
    classifier_block.append(f"]{newline}")
    bare = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
    urls_block = [f"[project.urls]{newline}"]
    urls_block.extend(
        f"{key if key and all(char in bare for char in key) else _toml_string(key)} = "
        f"{_toml_string(value)}{newline}"
        for key, value in urls.items()
    )
    edits: list[tuple[int, int, list[str]]] = []
    if classifier_span is None:
        edits.append((project_header + 1, project_header + 1, classifier_block))
    else:
        edits.append((classifier_span[0], classifier_span[1] + 1, classifier_block))
    if urls_span is not None:
        edits.append((urls_span[0], urls_span[1] + 1, urls_block))
    else:
        last = lines[-1]
        prefix = [newline] * (2 if not last.endswith(("\n", "\r")) else 0 if not last.strip() else 1)
        edits.append((len(lines), len(lines), [*prefix, *urls_block]))
    for start, end, replacement in sorted(edits, key=lambda edit: edit[0], reverse=True):
        lines[start:end] = replacement
    return "".join(lines)


def _validate_rendered(text: str, classifiers: tuple[str, ...], urls: dict[str, str], label: str) -> None:
    """Refuse a rendered member that does not parse or disagree with the root values."""
    data = _parse_toml(text, label)
    project = data.get("project") if isinstance(data, dict) else None
    if not isinstance(project, dict):
        raise ValueError(f"{label}: rendered manifest declares no [project] table")
    if project.get("classifiers") != list(classifiers):
        raise ValueError(f"{label}: rendered classifiers differ from root project.classifiers")
    if project.get("urls") != urls:
        raise ValueError(f"{label}: rendered urls differ from root project.urls")


def rendered_files(root: Path) -> dict[Path, str]:
    """Path to rendered text for SECURITY.md and every owned manifest."""
    versions = member_versions(root)
    classifiers, urls = _root_metadata(root)
    root_manifest = root / "pyproject.toml"
    rendered: dict[Path, str] = {}
    seen = 0
    for path in _manifest_paths(root):
        label = path.relative_to(root).as_posix()
        original = read_file_text(path)
        text = original if path == root_manifest else _render_metadata(original, classifiers, urls, label)
        text, found = _render_pins(text, versions, label)
        if path != root_manifest:
            _validate_rendered(text, classifiers, urls, label)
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
