"""Render SECURITY.md, internal pins, and shared project metadata from the release manifest.
release-please bumps member versions but never the pins naming them (#2016); classifiers
and [project.urls] are copied from the root manifest into every member (#2395).
"""

from __future__ import annotations

import json
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

from scripts.requirement_parse import Requirement, normalize_name, parse_requirement, requirement_name_start
from scripts.toml_document import (
    KeyPath,
    TextEdit,
    TextSpan,
    TomlArray,
    TomlDocument,
    TomlInlineTable,
    TomlKeyValue,
    TomlStatement,
    TomlTableHeader,
    TomlValue,
    apply_edits,
    assert_preserved,
    lex_document,
    path_label,
)
from utils.paths import REPO_ROOT, file_bytes, workspace_package_dirs
from utils.release_metadata_model import RootMetadata
from utils.text_lines import MarkedBlock, assert_marked_block_preserved, replace_marked_block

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


def _release_line(version: str) -> str:
    """The ``major.minor`` line the SECURITY.md table is keyed on."""
    parts = version.split(".")
    if len(parts) < 2 or any(not part.isdigit() for part in parts[:2]):
        raise ValueError(f"root version has no major.minor line: {version!r}")
    return f"{parts[0]}.{parts[1]}"


def _security_block(line: str) -> MarkedBlock:
    """The supported-versions block body for one release line."""
    return MarkedBlock(
        _BEGIN,
        _END,
        (
            "| Version | Supported     |",
            "|---------|---------------|",
            f"| {line}.x   | Yes (current) |",
            f"| < {line}   | No            |",
        ),
    )


def _render_security(text: str, line: str) -> str:
    """Replace the supported-versions block with the live release line's block."""
    return replace_marked_block(text, _security_block(line), "SECURITY.md")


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
    """Parse TOML text; refuse semantic errors as a labelled plain ValueError."""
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


def _inline_declarations(
    entries: tuple[TomlKeyValue, ...], parent: KeyPath
) -> tuple[tuple[KeyPath, TomlValue], ...]:
    """Every key path and value an inline table declares below ``parent``."""
    found: list[tuple[KeyPath, TomlValue]] = []
    for entry in entries:
        path = parent.child(*entry.path.segments)
        found.append((path, entry.value))
        if isinstance(entry.value, TomlInlineTable):
            found.extend(_inline_declarations(entry.value.entries, path))
    return tuple(found)


def _unsupported_owned_child(owned: KeyPath, statement: TomlStatement, exact_count: int) -> KeyPath | None:
    """The nested declaration path making one statement an unsupported owned spelling."""
    if not statement.path.starts_with(owned):
        return None
    path = statement.path
    if isinstance(statement, TomlTableHeader):
        if owned == _URLS and path == owned and not statement.array and exact_count == 1:
            return None
        return path
    if path != owned:
        direct = owned == _URLS and len(path.segments) == len(owned.segments) + 1
        if direct and not isinstance(statement.value, TomlInlineTable):
            return None
        return path
    if exact_count > 1:
        return path
    if not isinstance(statement.value, TomlInlineTable):
        return None
    nested = _inline_declarations(statement.value.entries, path)
    if owned != _URLS:
        return nested[0][0] if nested else path
    for entry_path, value in nested:
        if len(entry_path.segments) != len(owned.segments) + 1 or isinstance(value, TomlInlineTable):
            return entry_path
    return None


def _reject_unsupported_owned(document: TomlDocument, owned: KeyPath, label: str) -> None:
    """Refuse nested table declarations under owned metadata with an exact refusal."""
    exact_count = sum(1 for statement in document.statements if statement.path == owned)
    for statement in document.statements:
        child = _unsupported_owned_child(owned, statement, exact_count)
        if child is not None:
            raise ValueError(
                f"{label}: unsupported TOML spelling for owned metadata: "
                f"{path_label(owned)} cannot contain nested table {path_label(child)}"
            )


def _metadata_edits(
    document: TomlDocument,
    original: str,
    metadata: RootMetadata,
    label: str,
) -> list[TextEdit]:
    """Plan classifiers and [project.urls] edits against one parsed member document."""
    _reject_unsupported_owned(document, _CLASSIFIERS, label)
    _reject_unsupported_owned(document, _URLS, label)
    headers = [
        statement
        for statement in document.statements
        if isinstance(statement, TomlTableHeader) and statement.path == _PROJECT and not statement.array
    ]
    if not headers:
        parsed = _parse_toml(original, label)
        if not isinstance(parsed.get("project"), dict):
            raise ValueError(f"{label}: manifest declares no [project] table")
        raise ValueError(
            f"{label}: unsupported TOML spelling for owned metadata: project is not a [project] table"
        )
    header = headers[0]
    newline = document.line_ending.text
    classifier_kvs = document.find(_CLASSIFIERS)
    block = _classifier_block(metadata.classifiers, newline)
    if classifier_kvs:
        classifier_edit = TextEdit(classifier_kvs[0].line_span, block)
    else:
        point = TextSpan(header.line_span.end, header.line_span.end)
        classifier_edit = TextEdit(point, block)
    return [classifier_edit, *_urls_edits(document, _urls_block(metadata.urls, newline))]


def _urls_edits(document: TomlDocument, url_block: str) -> list[TextEdit]:
    """Plan the [project.urls] rewrite."""
    url_headers = [
        statement
        for statement in document.statements
        if isinstance(statement, TomlTableHeader) and statement.path == _URLS
    ]
    if url_headers:
        return [TextEdit(document.table_region(url_headers[0]), url_block)]
    owned = [statement for statement in document.descendants(_URLS) if isinstance(statement, TomlKeyValue)]
    return document.append_block_edits(url_block, removed=[statement.line_span for statement in owned])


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


def _version_edit_span(
    item: TomlValue, text: str, requirement: Requirement, raw: str, label: str
) -> TextSpan:
    """The raw literal offset span of the requirement's version token."""
    multiline = raw.startswith('"""') or raw.startswith("'''")
    content_start = 3 if multiline else 1
    content_end = len(raw) - (3 if multiline else 1)
    content = raw[content_start:content_end]
    if content == text:
        return TextSpan(content_start + requirement.version_start, content_start + requirement.version_end)
    offsets = _raw_offsets(content)
    if len(offsets) != len(text) + 1:
        raise ValueError(f"{label}: unsupported escaped requirement literal")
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
    original: str,
    versions: dict[str, str],
    label: str,
) -> list[TextEdit]:
    """Plan internal pin version rewrites paired with project.dependencies item spans."""
    _reject_unsupported_owned(document, _DEPENDENCIES, label)
    parsed = _parse_toml(original, label)
    kvs = document.find(_DEPENDENCIES)
    if len(kvs) != 1 or not isinstance(kvs[0].value, TomlArray):
        raise ValueError(f"{label}: project.dependencies is not a TOML array statement")
    array = kvs[0].value
    dependencies = _project_dependencies(parsed, label)
    edits: list[TextEdit] = []
    for dependency, item in zip(dependencies, array.items, strict=True):
        text = str(dependency)
        name, _end = requirement_name_start(text)
        member = versions.get(name)
        if member is None:
            continue
        requirement = parse_requirement(text)
        if requirement is None:
            continue
        if requirement.version == member:
            continue
        raw = document.text[item.span.start : item.span.end]
        span = _version_edit_span(item, text, requirement, raw, label)
        edits.append(
            TextEdit(
                TextSpan(item.span.start + span.start, item.span.start + span.end),
                member,
            )
        )
    return edits


def _verify_manifest(data: dict[str, object], versions: dict[str, str], label: str) -> int:
    """Refuse rendered internal pins that are unrenderable; return how many were seen."""
    dependencies = _project_dependencies(data, label)
    seen = 0
    for dependency in dependencies:
        text = str(dependency)
        name, _end = requirement_name_start(text)
        member = versions.get(name)
        if member is None:
            continue
        if parse_requirement(text) is None:
            raise ValueError(f"{label}: internal pin {dependency!r} is not a >=/== pin")
        seen += 1
    return seen


def _render_manifest(
    original: str,
    versions: dict[str, str],
    metadata: RootMetadata,
    label: str,
    *,
    is_root: bool,
    manifest_oracle: Callable[..., None] = assert_preserved,
) -> tuple[str, int]:
    """Apply metadata and pin plans, then run both preservation oracles."""
    document = lex_document(original, label)
    edits: list[TextEdit] = []
    if not is_root:
        edits.extend(_metadata_edits(document, original, metadata, label))
    edits.extend(_pin_edits(document, original, versions, label))
    text = apply_edits(original, edits, label) if edits else original
    rendered_data = _parse_toml(text, label)
    owned = (_DEPENDENCIES,) if is_root else (_CLASSIFIERS, _URLS, _DEPENDENCIES)
    manifest_oracle(original, text, owned, label, edits=edits)
    return text, _verify_manifest(rendered_data, versions, label)


def rendered_files(root: Path, *, manifest_oracle: Callable[..., None] = assert_preserved) -> dict[Path, str]:
    """Path to rendered text for SECURITY.md and every owned manifest.

    ``manifest_oracle`` is an approved seam: no public input can violate the
    post-edit byte oracle while the edit planner is correct.
    """
    security_line = _release_line(_root_version(root))
    versions = member_versions(root)
    metadata = _root_metadata(root)
    root_manifest = root / "pyproject.toml"
    rendered: dict[Path, str] = {}
    seen = 0
    for path in _manifest_paths(root):
        label = path.relative_to(root).as_posix()
        original = file_bytes(path).decode("utf-8")
        text, found = _render_manifest(
            original,
            versions,
            metadata,
            label,
            is_root=path == root_manifest,
            manifest_oracle=manifest_oracle,
        )
        rendered[path] = text
        seen += found
    security = root / "SECURITY.md"
    security_original = file_bytes(security).decode("utf-8")
    security_block = _security_block(security_line)
    security_text = _render_security(security_original, security_line)
    assert_marked_block_preserved(security_original, security_text, security_block, "SECURITY.md")
    rendered[security] = security_text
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


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    """Render in place by default; ``--check`` only reports the stale files."""
    args = sys.argv[1:] if argv is None else argv
    if args == ["--check"]:
        stale = check(root)
        for path in stale:
            print(f"{DRIFT_VERDICT}: {path.relative_to(root).as_posix()}")
        return 1 if stale else 0
    if args:
        print("usage: python -m scripts.render_release_pins [--check]", file=sys.stderr)
        return 2
    render(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
