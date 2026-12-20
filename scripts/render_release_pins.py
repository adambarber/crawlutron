"""Render SECURITY.md, internal pins, and shared project metadata from the release manifest.
release-please bumps member versions but never the pins naming them (#2016); classifiers
and [project.urls] are copied from the root manifest into every member (#2395).
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

from scripts.requirement_parse import Requirement, normalize_name, parse_requirement, requirement_name_start
from scripts.toml_document import (
    KeyPath,
    StringStyle,
    TextEdit,
    TextSpan,
    TomlArray,
    TomlDocument,
    TomlKeyValue,
    TomlString,
    TomlTableHeader,
    apply_edits,
    assert_preserved,
    lex_toml,
)
from utils.paths import REPO_ROOT, file_bytes, workspace_package_dirs
from utils.release_metadata_model import RootMetadata

_REPO_ROOT = REPO_ROOT
_MANIFEST = ".release-please-manifest.json"
_CONFIG = "release-please-config.json"
_BEGIN = "<!-- SUPPORTED_VERSIONS:BEGIN -->"
_END = "<!-- SUPPORTED_VERSIONS:END -->"
#: The one line --check prints per stale file; tests pin this string.
DRIFT_VERDICT = "release pins differ from the manifest-rendered files"

_PROJECT = KeyPath(("project",))
_CLASSIFIERS = KeyPath(("project", "classifiers"))
_URLS = KeyPath(("project", "urls"))
_DEPENDENCIES = KeyPath(("project", "dependencies"))


def _table(root: Path, filename: str) -> dict[str, object]:
    """One JSON table at ``root``, refusing a non-mapping document."""
    loaded: object = json.loads(file_bytes(root / filename).decode("utf-8"))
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
        versions[normalize_name(name)] = version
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


def _version_tuple(version: str) -> tuple[int, ...]:
    """A dotted numeric version as ints, shaped like the gate parses it."""
    parts = version.split(".")
    if any(not part.isdigit() for part in parts):
        raise ValueError(f"not a numeric dotted version: {version!r}")
    return tuple(int(part) for part in (*parts, "0", "0")[:3])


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


def _parse_toml(text: str, label: str) -> dict[str, object]:
    """Parse TOML text, turning decode errors into a named plain ValueError."""
    try:
        loaded = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{label}: not valid TOML: {error}") from error
    return {str(key): value for key, value in loaded.items()}


def _root_metadata(root: Path) -> RootMetadata:
    """Root project.classifiers and project.urls, refusing absent or wrongly typed fields."""
    parsed = _parse_toml(file_bytes(root / "pyproject.toml").decode("utf-8"), "root pyproject.toml")
    project = parsed.get("project")
    if not isinstance(project, dict):
        raise ValueError("root pyproject.toml declares no [project] table")
    classifiers = project.get("classifiers")
    if not isinstance(classifiers, list) or not classifiers:
        raise ValueError("root pyproject.toml project.classifiers must be a non-empty list of strings")
    if not all(isinstance(item, str) and item for item in classifiers):
        raise ValueError("root pyproject.toml project.classifiers must be a non-empty list of strings")
    urls = project.get("urls")
    if not isinstance(urls, dict) or not urls:
        raise ValueError("root pyproject.toml project.urls must be a non-empty table of strings")
    if not all(
        isinstance(key, str) and key and isinstance(value, str) and value for key, value in urls.items()
    ):
        raise ValueError("root pyproject.toml project.urls must be a non-empty table of strings")
    return RootMetadata(
        tuple(str(item) for item in classifiers), {str(key): str(value) for key, value in urls.items()}
    )


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _classifier_block(classifiers: tuple[str, ...], newline: str) -> str:
    lines = [f"classifiers = [{newline}"]
    lines.extend(f"    {_toml_string(item)},{newline}" for item in classifiers)
    lines.append(f"]{newline}")
    return "".join(lines)


def _bare_url_key(key: str) -> str:
    bare = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
    if key and all(char in bare for char in key):
        return key
    return _toml_string(key)


def _urls_block(urls: dict[str, str], newline: str) -> str:
    lines = [f"[project.urls]{newline}"]
    lines.extend(f"{_bare_url_key(key)} = {_toml_string(value)}{newline}" for key, value in urls.items())
    return "".join(lines)


def _metadata_edits(
    document: TomlDocument,
    parsed: dict[str, object],
    metadata: RootMetadata,
    label: str,
) -> list[TextEdit]:
    """Plan classifiers and [project.urls] edits against one parsed member document."""
    classifiers, urls = metadata.classifiers, metadata.urls
    headers = [
        statement
        for statement in document.statements
        if isinstance(statement, TomlTableHeader) and statement.path == _PROJECT and not statement.array
    ]
    if not headers:
        if not isinstance(parsed.get("project"), dict):
            raise ValueError(f"{label}: manifest declares no [project] table")
        raise ValueError(
            f"{label}: unsupported TOML spelling for owned metadata: project is not a [project] table"
        )
    if len(headers) != 1:
        raise ValueError(f"{label}: unsupported TOML spelling for owned metadata: project table repeats")
    header = headers[0]
    newline = _newline(document.text)
    edits: list[TextEdit] = []
    classifier_kvs = document.find(_CLASSIFIERS)
    block = _classifier_block(classifiers, newline)
    if len(classifier_kvs) > 1:
        raise ValueError(f"{label}: unsupported TOML spelling for owned metadata: classifiers repeats")
    if classifier_kvs:
        edits.append(TextEdit(classifier_kvs[0].line_span, block))
    else:
        point = TextSpan(header.line_span.end, header.line_span.end)
        edits.append(TextEdit(point, block))
    url_block = _urls_block(urls, newline)
    url_headers = [
        statement
        for statement in document.statements
        if isinstance(statement, TomlTableHeader) and statement.path == _URLS
    ]
    if url_headers:
        if len(url_headers) != 1 or url_headers[0].array:
            raise ValueError(f"{label}: unsupported TOML spelling for owned metadata: project.urls repeats")
        edits.append(TextEdit(document.table_region(url_headers[0]), url_block))
    else:
        owned_statements = [
            statement for statement in document.descendants(_URLS) if isinstance(statement, TomlKeyValue)
        ]
        for statement in owned_statements:
            edits.append(TextEdit(statement.line_span, ""))
        prefix = "" if document.text.endswith("\n") else newline
        edits.append(TextEdit(TextSpan(len(document.text), len(document.text)), prefix + url_block))
    return edits


def _raw_offsets(content: str) -> list[int]:
    """Raw content offset after each decoded character of a basic string."""
    positions = [0]
    index = 0
    while index < len(content):
        if content[index] != "\\":
            index += 1
        else:
            escape = content[index + 1] if index + 1 < len(content) else ""
            if escape in ("u", "U"):
                index += 6 if escape == "u" else 10
            else:
                index += 2
        positions.append(index)
    return positions


def _version_edit_span(item: TomlString, text: str, requirement: Requirement, raw: str) -> TextSpan:
    """The raw literal offset span of the requirement's version token."""
    multiline = item.style in (StringStyle.MULTILINE_BASIC, StringStyle.MULTILINE_LITERAL)
    content_start = 3 if multiline else 1
    content_end = len(raw) - (3 if multiline else 1)
    content = raw[content_start:content_end]
    if content == text:
        return TextSpan(content_start + requirement.version_start, content_start + requirement.version_end)
    offsets = _raw_offsets(content)
    if len(offsets) != len(text) + 1:
        raise ValueError("unsupported escaped requirement literal")
    return TextSpan(
        content_start + offsets[requirement.version_start],
        content_start + offsets[requirement.version_end],
    )


def _project_dependencies(data: dict[str, object], label: str) -> list[object]:
    project = data.get("project")
    dependencies = project.get("dependencies") if isinstance(project, dict) else None
    if not isinstance(dependencies, list):
        raise ValueError(f"{label} declares no project dependencies")
    return dependencies


def _pin_edits(
    document: TomlDocument,
    parsed: dict[str, object],
    versions: dict[str, str],
    label: str,
) -> list[TextEdit]:
    """Plan internal pin version rewrites paired with project.dependencies item spans."""
    dependencies = _project_dependencies(parsed, label)
    kvs = document.find(_DEPENDENCIES)
    if len(kvs) != 1 or not isinstance(kvs[0].value, TomlArray):
        raise ValueError(f"{label}: project.dependencies is not a TOML array statement")
    array = kvs[0].value
    if len(array.items) != len(dependencies):
        raise ValueError(
            f"{label}: project.dependencies array has {len(array.items)} items for {len(dependencies)} parsed"
        )
    edits: list[TextEdit] = []
    for dependency, item in zip(dependencies, array.items, strict=True):
        text = str(dependency)
        name, _end = requirement_name_start(text)
        member = versions.get(name)
        if member is None:
            continue
        requirement = parse_requirement(text)
        if requirement is None:
            raise ValueError(f"{label}: internal pin {dependency!r} is not a >=/== pin")
        if requirement.version == member:
            continue
        if not isinstance(item, TomlString):
            raise ValueError(f"{label}: internal pin {dependency!r} is not a TOML string literal")
        raw = document.text[item.span.start : item.span.end]
        span = _version_edit_span(item, text, requirement, raw)
        edits.append(
            TextEdit(
                TextSpan(item.span.start + span.start, item.span.start + span.end),
                member,
            )
        )
    return edits


def _verify_manifest(data: dict[str, object], versions: dict[str, str], label: str) -> int:
    """Refuse rendered internal pins that are unrenderable or mis-versioned."""
    dependencies = _project_dependencies(data, label)
    seen = 0
    for dependency in dependencies:
        text = str(dependency)
        name, _end = requirement_name_start(text)
        member = versions.get(name)
        if member is None:
            continue
        parsed = parse_requirement(text)
        if parsed is None:
            raise ValueError(f"{label}: internal pin {dependency!r} is not a >=/== pin")
        if _version_tuple(parsed.version) != _version_tuple(member):
            raise ValueError(f"{label}: internal pin {dependency!r} names {parsed.version}, not {member}")
        seen += 1
    return seen


def _validate_rendered(data: dict[str, object], metadata: RootMetadata, label: str) -> None:
    """Refuse a rendered member that does not parse or disagree with the root values."""
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError(f"{label}: rendered manifest declares no [project] table")
    if project.get("classifiers") != list(metadata.classifiers):
        raise ValueError(f"{label}: rendered classifiers differ from root project.classifiers")
    if project.get("urls") != metadata.urls:
        raise ValueError(f"{label}: rendered urls differ from root project.urls")


def _render_manifest(
    original: str,
    parsed: dict[str, object],
    versions: dict[str, str],
    metadata: RootMetadata,
    label: str,
    *,
    is_root: bool,
) -> tuple[str, int]:
    """Apply metadata and pin plans, then run both preservation oracles."""
    document = lex_toml(original)
    edits: list[TextEdit] = []
    if not is_root:
        edits.extend(_metadata_edits(document, parsed, metadata, label))
    edits.extend(_pin_edits(document, parsed, versions, label))
    text = apply_edits(original, edits, label) if edits else original
    rendered_data = _parse_toml(text, label)
    owned = (_DEPENDENCIES,) if is_root else (_CLASSIFIERS, _URLS, _DEPENDENCIES)
    assert_preserved(original, text, owned, label)
    if not is_root:
        _validate_rendered(rendered_data, metadata, label)
    return text, _verify_manifest(rendered_data, versions, label)


def rendered_files(root: Path) -> dict[Path, str]:
    """Path to rendered text for SECURITY.md and every owned manifest."""
    versions = member_versions(root)
    metadata = _root_metadata(root)
    root_manifest = root / "pyproject.toml"
    rendered: dict[Path, str] = {}
    seen = 0
    for path in _manifest_paths(root):
        label = path.relative_to(root).as_posix()
        original = file_bytes(path).decode("utf-8")
        parsed = _parse_toml(original, label)
        text, found = _render_manifest(
            original,
            parsed,
            versions,
            metadata,
            label,
            is_root=path == root_manifest,
        )
        rendered[path] = text
        seen += found
    security = root / "SECURITY.md"
    rendered[security] = _render_security(
        file_bytes(security).decode("utf-8"), _release_line(_root_version(root))
    )
    if seen == 0:
        raise ValueError("no internal pins found; the render would be vacuous")
    return rendered


def check(root: Path) -> list[Path]:
    """Owned files whose committed bytes differ from their rendered text."""
    return [path for path, text in rendered_files(root).items() if file_bytes(path) != text.encode("utf-8")]


def render(root: Path) -> list[Path]:
    """Write every owned file whose rendered text differs; return those paths."""
    written: list[Path] = []
    for path, text in rendered_files(root).items():
        if file_bytes(path) != text.encode("utf-8"):
            path.write_bytes(text.encode("utf-8"))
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
