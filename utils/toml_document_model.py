"""Typed TOML 1.0 span model: enums, frozen records and span query document."""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass

from utils.text_lines import LineEnding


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
    SPACE_SEPARATED_DATETIME = "space-separated datetime"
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
        """The header line plus every statement line owned by that table."""
        start = header.line_span.start
        end = header.line_span.end
        for statement in self.statements:
            if statement.line_span.start <= start:
                continue
            if isinstance(statement, TomlTableHeader):
                break
            end = max(end, statement.line_span.end)
        return TextSpan(start, end)

    @property
    def line_ending(self) -> LineEnding:
        """The first structural newline token's ending; LF when the document has none."""
        for token in self.tokens:
            if token.kind is TokenKind.NEWLINE:
                raw = self.text[token.span.start : token.span.end]
                return LineEnding.CRLF if raw == "\r\n" else LineEnding.LF
        return LineEnding.LF

    def append_block_edits(self, block: str, removed: Sequence[TextSpan] = ()) -> list[TextEdit]:
        """Plan in-place removals plus one appended-block edit owning its EOF boundary."""
        spans = sorted(removed, key=lambda span: (span.start, span.end))
        cursor = 0
        for span in spans:
            if span.start < 0 or span.end < span.start or span.end > len(self.text):
                raise ValueError(
                    f"removed span ({span.start}, {span.end}) is out of bounds "
                    f"for text length {len(self.text)}"
                )
            if span.start < cursor:
                raise ValueError(
                    f"removed span ({span.start}, {span.end}) overlaps "
                    f"an earlier removed span ending at {cursor}"
                )
            cursor = span.end
        trailing_reversed: list[TextSpan] = []
        boundary = len(self.text)
        for span in reversed(spans):
            if span.end != boundary:
                break
            trailing_reversed.append(span)
            boundary = span.start
        trailing = list(reversed(trailing_reversed))
        non_trailing = spans[: len(spans) - len(trailing)]
        append_start = trailing[0].start if trailing else len(self.text)
        prefix = self.text[:append_start]
        replacement = block if prefix.endswith("\n") else self.line_ending.text + block
        edits = [TextEdit(span, "") for span in non_trailing]
        edits.append(
            TextEdit(TextSpan(append_start, len(self.text)), replacement, EditOwnership.APPENDED_BLOCK)
        )
        return edits


class EditOwnership(enum.Enum):
    """How an edit's replacement relates to the document's owned spans."""

    IN_PLACE = "in_place"
    APPENDED_BLOCK = "appended_block"


@dataclass(frozen=True)
class TextEdit:
    """A replacement of one original-offset span with its ownership kind."""

    span: TextSpan
    replacement: str
    ownership: EditOwnership = EditOwnership.IN_PLACE
