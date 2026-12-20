"""Typed TOML span facade: re-exports the model and owns the procedural checks."""

from __future__ import annotations

import tomllib
from collections.abc import Iterable, Sequence

from utils.toml_document_model import (
    KeyPath as KeyPath,
)
from utils.toml_document_model import (
    LexFailure as LexFailure,
)
from utils.toml_document_model import (
    StatementKind as StatementKind,
)
from utils.toml_document_model import (
    StringStyle as StringStyle,
)
from utils.toml_document_model import (
    TextEdit as TextEdit,
)
from utils.toml_document_model import (
    TextSpan as TextSpan,
)
from utils.toml_document_model import (
    TokenKind as TokenKind,
)
from utils.toml_document_model import (
    TomlArray as TomlArray,
)
from utils.toml_document_model import (
    TomlDocument as TomlDocument,
)
from utils.toml_document_model import (
    TomlInlineTable as TomlInlineTable,
)
from utils.toml_document_model import (
    TomlKeyValue as TomlKeyValue,
)
from utils.toml_document_model import (
    TomlLexError as TomlLexError,
)
from utils.toml_document_model import (
    TomlScalar as TomlScalar,
)
from utils.toml_document_model import (
    TomlStatement as TomlStatement,
)
from utils.toml_document_model import (
    TomlString as TomlString,
)
from utils.toml_document_model import (
    TomlTableHeader as TomlTableHeader,
)
from utils.toml_document_model import (
    TomlToken as TomlToken,
)
from utils.toml_document_model import (
    TomlValue as TomlValue,
)


def lex_toml(text: str) -> TomlDocument:
    """Lex and parse TOML text into a span document, refusing unmodellable spelling."""
    from scripts.toml_syntax import parse_document

    tokens, statements = parse_document(text)
    return TomlDocument(text, tokens, statements)


def lex_document(text: str, label: str) -> TomlDocument:
    """Lex TOML text, refusing unmodellable spelling with a labelled plain ValueError."""
    try:
        return lex_toml(text)
    except TomlLexError as error:
        raise ValueError(f"{label}: not valid TOML: {error}") from error


def apply_edits(text: str, edits: Sequence[TextEdit], label: str) -> str:
    """Validate and apply edits over original offsets in one deterministic pass."""
    ordered = sorted(edits, key=lambda edit: (edit.span.start, edit.span.end))
    pieces: list[str] = []
    cursor = 0
    for edit in ordered:
        start, end = edit.span.start, edit.span.end
        if start < 0 or end < start or end > len(text):
            raise ValueError(
                f"{label}: edit span ({start}, {end}) is out of bounds for text length {len(text)}"
            )
        if start < cursor:
            if start == end:
                raise ValueError(
                    f"{label}: insertion at {start} falls inside an earlier edit ending at {cursor}"
                )
            raise ValueError(f"{label}: edit ({start}, {end}) overlaps an earlier edit ending at {cursor}")
        pieces.append(text[cursor:start])
        pieces.append(edit.replacement)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _owned_spans(document: TomlDocument, owned: tuple[KeyPath, ...]) -> list[TextSpan]:
    spans: list[TextSpan] = []
    for statement in document.statements:
        if not any(statement.path.starts_with(path) for path in owned):
            continue
        if isinstance(statement, TomlTableHeader):
            spans.append(document.table_region(statement))
        else:
            spans.append(statement.line_span)
    return spans


def _outside_text(document: TomlDocument, owned: tuple[KeyPath, ...]) -> str:
    spans = sorted(_owned_spans(document, owned), key=lambda span: (span.start, span.end))
    pieces: list[str] = []
    cursor = 0
    for span in spans:
        if span.start < cursor:
            cursor = max(cursor, span.end)
            continue
        pieces.append(document.text[cursor : span.start])
        cursor = span.end
    pieces.append(document.text[cursor:])
    return "".join(pieces)


def _is_owned(path: KeyPath, owned: tuple[KeyPath, ...]) -> bool:
    return any(path == owned_path or path.starts_with(owned_path) for owned_path in owned)


def _prune(value: object, path: KeyPath, owned: tuple[KeyPath, ...]) -> object:
    if isinstance(value, dict):
        return {
            key: _prune(item, path.child(str(key)), owned)
            for key, item in value.items()
            if not _is_owned(path.child(str(key)), owned)
        }
    if isinstance(value, list):
        return [_prune(item, path, owned) for item in value]
    return value


def _same_tree(original: object, rendered: object, path: KeyPath, label: str) -> None:
    if type(original) is not type(rendered):
        raise ValueError(
            f"{label}: non-owned {path_label(path)} changed type "
            f"{type(original).__name__} -> {type(rendered).__name__}"
        )
    if isinstance(original, dict) and isinstance(rendered, dict):
        if list(original) != list(rendered):
            raise ValueError(f"{label}: non-owned {path_label(path)} keys changed")
        for key in original:
            _same_tree(original[key], rendered[key], path.child(str(key)), label)
        return
    if isinstance(original, list) and isinstance(rendered, list):
        if len(original) != len(rendered):
            raise ValueError(f"{label}: non-owned {path_label(path)} length changed")
        for index, (left, right) in enumerate(zip(original, rendered, strict=True)):
            _same_tree(left, right, path.child(str(index)), label)
        return
    if original != rendered:
        raise ValueError(f"{label}: non-owned {path_label(path)} changed value")


def path_label(path: KeyPath) -> str:
    """The dotted label a refusal names a key path by."""
    return ".".join(path.segments) if path.segments else "<root>"


def _loads(text: str, label: str) -> dict[str, object]:
    try:
        loaded = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{label}: not valid TOML: {error}") from error
    return loaded


def assert_preserved(original: str, rendered: str, owned: Iterable[KeyPath], label: str) -> None:
    """Refuse any rewrite that changes non-owned values, types or outside bytes."""
    owned_paths = tuple(owned)
    left_doc = lex_document(original, label)
    right_doc = lex_document(rendered, label)
    left = _loads(original, label)
    right = _loads(rendered, label)
    _same_tree(
        _prune(left, KeyPath(()), owned_paths),
        _prune(right, KeyPath(()), owned_paths),
        KeyPath(()),
        label,
    )
    if _outside_text(left_doc, owned_paths) != _outside_text(right_doc, owned_paths):
        raise ValueError(f"{label}: bytes outside owned spans changed")
