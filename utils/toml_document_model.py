"""Typed TOML 1.0 span model: enums, frozen records and span query document."""

from __future__ import annotations

import enum
from dataclasses import dataclass


class TokenKind(enum.Enum):
    """Every lexical region a flat TOML token stream can carry."""

    WHITESPACE = "whitespace"
    NEWLINE = "newline"
    COMMENT = "comment"
    BARE = "bare"
    STRING = "string"
    EQUALS = "equals"
    DOT = "dot"
    COMMA = "comma"
    LBRACKET = "lbracket"
    RBRACKET = "rbracket"
    LBRACE = "lbrace"
    RBRACE = "rbrace"


class StringStyle(enum.Enum):
    """The four TOML string literal spellings."""

    BASIC = "basic"
    LITERAL = "literal"
    MULTILINE_BASIC = "multiline_basic"
    MULTILINE_LITERAL = "multiline_literal"


class StatementKind(enum.Enum):
    """The two statement kinds a TOML document exposes."""

    KEY_VALUE = "key_value"
    TABLE_HEADER = "table_header"


class LexFailure(enum.Enum):
    """Typed reasons the lexer refuses a spelling it cannot model."""

    UNTERMINATED_STRING = "unterminated string"
    INVALID_ESCAPE = "invalid escape"
    INVALID_UNICODE_ESCAPE = "invalid unicode escape"
    MULTILINE_QUOTE_RUN = "multiline quote run of six or more"
    INLINE_TABLE_NEWLINE = "newline inside inline table"
    INLINE_TABLE_TRAILING_COMMA = "trailing comma in inline table"
    INVALID_INLINE_TABLE = "invalid inline table entry"
    INVALID_ARRAY = "invalid array element"
    INVALID_KEY = "invalid key"
    INVALID_SCALAR = "invalid scalar"
    MISSING_EQUALS = "missing equals"
    MISSING_VALUE = "missing value"
    UNEXPECTED_CHARACTER = "unexpected character"
    INVALID_STATEMENT = "invalid statement"


@dataclass(frozen=True)
class TextSpan:
    """A half-open code-point span in the original decoded string."""

    start: int
    end: int


@dataclass(frozen=True)
class TomlToken:
    """One lexical token whose slice joins to the document text."""

    kind: TokenKind
    span: TextSpan


@dataclass(frozen=True)
class KeyPath:
    """A dotted key path; segments are already decoded."""

    segments: tuple[str, ...]

    def starts_with(self, prefix: KeyPath) -> bool:
        """Whether this path equals ``prefix`` or descends from it."""
        return self.segments[: len(prefix.segments)] == prefix.segments

    def child(self, *segments: str) -> KeyPath:
        """Append decoded segments to this path."""
        return KeyPath((*self.segments, *segments))


@dataclass(frozen=True)
class TomlString:
    """A string value literal, including its delimiters and style."""

    span: TextSpan
    style: StringStyle


@dataclass(frozen=True)
class TomlScalar:
    """A non-string scalar value token span."""

    span: TextSpan


@dataclass(frozen=True)
class TomlArray:
    """An array value with its item values and whole-array span."""

    items: tuple[TomlValue, ...]
    span: TextSpan


@dataclass(frozen=True)
class TomlInlineTable:
    """A single-line inline table with its entries and whole span."""

    entries: tuple[TomlKeyValue, ...]
    span: TextSpan


TomlValue = TomlString | TomlScalar | TomlArray | TomlInlineTable


@dataclass(frozen=True)
class TomlKeyValue:
    """One key=value statement; ``path`` is absolute under its table header."""

    path: KeyPath
    key_span: TextSpan
    value: TomlValue
    line_span: TextSpan

    @property
    def kind(self) -> StatementKind:
        """This statement's kind discriminator."""
        return StatementKind.KEY_VALUE


@dataclass(frozen=True)
class TomlTableHeader:
    """One ``[table]`` or ``[[array-table]]`` header line."""

    path: KeyPath
    array: bool
    line_span: TextSpan

    @property
    def kind(self) -> StatementKind:
        """This statement's kind discriminator."""
        return StatementKind.TABLE_HEADER


TomlStatement = TomlKeyValue | TomlTableHeader


class TomlLexError(ValueError):
    """A typed refusal for text the lexer cannot model."""

    def __init__(self, failure: LexFailure, detail: str) -> None:
        super().__init__(f"{failure.value}: {detail}")
        self.failure = failure
        self.detail = detail


@dataclass(frozen=True)
class TomlDocument:
    """The token partition, parsed statements and span queries for one text."""

    text: str
    tokens: tuple[TomlToken, ...]
    statements: tuple[TomlStatement, ...]

    def find(self, path: KeyPath) -> tuple[TomlKeyValue, ...]:
        """Every key-value statement whose absolute path equals ``path``."""
        return tuple(
            statement
            for statement in self.statements
            if isinstance(statement, TomlKeyValue) and statement.path == path
        )

    def descendants(self, path: KeyPath) -> tuple[TomlStatement, ...]:
        """Every statement at ``path`` or below it, in document order."""
        return tuple(statement for statement in self.statements if statement.path.starts_with(path))

    def key_value_spans(self, path: KeyPath) -> tuple[TextSpan, ...]:
        """The line spans of every key-value statement whose path equals ``path``."""
        return tuple(statement.line_span for statement in self.find(path))

    def table_region(self, header: TomlTableHeader) -> TextSpan:
        """The header line through its last non-blank line, before the next table."""
        start = header.line_span.start
        later = [
            statement.line_span.start
            for statement in self.statements
            if isinstance(statement, TomlTableHeader) and statement.line_span.start > start
        ]
        boundary = min(later, default=len(self.text))
        chunk = self.text[start:boundary]
        lines = chunk.splitlines(keepends=True)
        end = start + len(chunk)
        while lines and not lines[-1].strip():
            end -= len(lines.pop())
        return TextSpan(start, end)


@dataclass(frozen=True)
class TextEdit:
    """A replacement of one original-offset span."""

    span: TextSpan
    replacement: str
