"""Typed TOML statement parser that produces a TomlDocument over lexed tokens."""

from __future__ import annotations

import tomllib
from bisect import bisect_left, bisect_right

from utils.toml_document_model import (
    KeyPath,
    LexFailure,
    StringStyle,
    TextSpan,
    TokenKind,
    TomlArray,
    TomlInlineTable,
    TomlKeyValue,
    TomlLexError,
    TomlScalar,
    TomlStatement,
    TomlString,
    TomlTableHeader,
    TomlToken,
    TomlValue,
)
from utils.toml_lexer import decode_basic_content, lex_tokens

_SCALAR_CHARS = "+-_.:"
_SPACE_CHAR = " "


class _Parser:
    def __init__(self, text: str, tokens: tuple[TomlToken, ...]) -> None:
        self.text = text
        self.tokens = tokens
        self.index = 0
        self.statements: list[TomlStatement] = []
        self.table = KeyPath(())
        self.starts, self.ends = self._line_bounds()

    def _line_bounds(self) -> tuple[tuple[int, ...], tuple[int, ...]]:
        starts = [0]
        ends: list[int] = []
        cursor = 0
        for token in self.tokens:
            if token.kind is TokenKind.NEWLINE:
                ends.append(token.span.end)
                starts.append(token.span.end)
                cursor = token.span.end
        if cursor < len(self.text) or not ends:
            ends.append(len(self.text))
        return tuple(starts), tuple(ends)

    def _line_span(self, start_offset: int, end_offset: int) -> TextSpan:
        first = max(0, bisect_right(self.starts, start_offset) - 1)
        last = bisect_left(self.ends, end_offset)
        return TextSpan(self.starts[first], self.ends[last])

    def _peek(self) -> TomlToken | None:
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def _take(self) -> TomlToken:
        token = self._peek()
        if token is None:
            raise TomlLexError(LexFailure.INVALID_STATEMENT, "unexpected end of document")
        self.index += 1
        return token

    def _take_string(self) -> tuple[TomlToken, str]:
        token = self._take()
        return token, self.text[token.span.start : token.span.end]

    def _skip_space(self) -> None:
        while (token := self._peek()) is not None and token.kind is TokenKind.WHITESPACE:
            self.index += 1

    def _skip_trivia(self) -> None:
        while (token := self._peek()) is not None and token.kind in (
            TokenKind.WHITESPACE,
            TokenKind.COMMENT,
            TokenKind.NEWLINE,
        ):
            self.index += 1

    def parse(self) -> tuple[TomlStatement, ...]:
        self._skip_trivia()
        while (token := self._peek()) is not None:
            if token.kind is TokenKind.LBRACKET:
                self._parse_header()
            else:
                self._parse_key_value(top_level=True)
            self._skip_trivia()
        return tuple(self.statements)

    def _key_segment(self) -> tuple[str, TextSpan]:
        token = self._peek()
        if token is None:
            raise TomlLexError(LexFailure.INVALID_KEY, "expected key segment")
        if token.kind is TokenKind.STRING:
            token, raw = self._take_string()
            if raw.startswith('"""') or raw.startswith("'''"):
                raise TomlLexError(LexFailure.INVALID_KEY, "multiline string is not a key")
            if raw[0] == '"':
                return decode_basic_content(raw[1:-1]), token.span
            return raw[1:-1], token.span
        if token.kind is TokenKind.BARE:
            self.index += 1
            raw = self.text[token.span.start : token.span.end]
            if not raw or any(not _is_key_char(char) for char in raw):
                raise TomlLexError(LexFailure.INVALID_KEY, raw)
            return raw, token.span
        raise TomlLexError(LexFailure.INVALID_KEY, f"token {token.kind.value} at {token.span.start}")

    def _dotted_key(self) -> tuple[KeyPath, TextSpan]:
        value, first_span = self._key_segment()
        last_span = first_span
        segments = [value]
        self._skip_space()
        while (token := self._peek()) is not None and token.kind is TokenKind.DOT:
            self.index += 1
            self._skip_space()
            value, last_span = self._key_segment()
            segments.append(value)
            self._skip_space()
        return KeyPath(tuple(segments)), TextSpan(first_span.start, last_span.end)

    def _parse_header(self) -> None:
        opening = self._take()
        array = False
        second = self._peek()
        if second is not None and second.kind is TokenKind.LBRACKET and second.span.start == opening.span.end:
            array = True
            self.index += 1
        self._skip_space()
        path, _key_span = self._dotted_key()
        self._skip_space()
        closing = self._take()
        if closing.kind is not TokenKind.RBRACKET:
            raise TomlLexError(LexFailure.INVALID_STATEMENT, "table header missing closing bracket")
        if array:
            second_close = self._take()
            if second_close.kind is not TokenKind.RBRACKET or second_close.span.start != closing.span.end:
                raise TomlLexError(LexFailure.INVALID_STATEMENT, "array table header missing closing ]]")
        self._statement_tail()
        line_span = self._line_span(opening.span.start, closing.span.end)
        self.statements.append(TomlTableHeader(path, array, line_span))
        self.table = path

    def _statement_tail(self) -> None:
        self._skip_space()
        token = self._peek()
        if token is not None and token.kind is TokenKind.COMMENT:
            self.index += 1
            token = self._peek()
        if token is None:
            return
        if token.kind is TokenKind.NEWLINE:
            self.index += 1
            return
        raise TomlLexError(
            LexFailure.INVALID_STATEMENT, f"trailing token {token.kind.value} at {token.span.start}"
        )

    def _parse_key_value(self, *, top_level: bool, in_inline: bool = False) -> TomlKeyValue:
        key_path, key_span = self._dotted_key()
        self._skip_space()
        token = self._peek()
        if token is None or token.kind is not TokenKind.EQUALS:
            raise TomlLexError(LexFailure.MISSING_EQUALS, f"key ending at {key_span.end}")
        self.index += 1
        self._skip_space()
        if in_inline:
            token = self._peek()
            if token is not None and token.kind in (TokenKind.NEWLINE, TokenKind.COMMENT):
                raise TomlLexError(
                    LexFailure.INLINE_TABLE_NEWLINE, f"newline inside inline table at {token.span.start}"
                )
        value = self._parse_value()
        if top_level:
            self._statement_tail()
            absolute = self.table.child(*key_path.segments) if self.table.segments else key_path
            line_span = self._line_span(key_span.start, value.span.end)
            statement = TomlKeyValue(absolute, key_span, value, line_span)
            self.statements.append(statement)
            return statement
        return TomlKeyValue(key_path, key_span, value, TextSpan(key_span.start, value.span.end))

    def _parse_value(self) -> TomlValue:
        token = self._peek()
        if token is None or token.kind is TokenKind.NEWLINE:
            raise TomlLexError(LexFailure.MISSING_VALUE, "value expected")
        if token.kind is TokenKind.STRING:
            token, raw = self._take_string()
            if raw.startswith('"""'):
                style = StringStyle.MULTILINE_BASIC
            elif raw.startswith("'''"):
                style = StringStyle.MULTILINE_LITERAL
            elif raw.startswith('"'):
                style = StringStyle.BASIC
            else:
                style = StringStyle.LITERAL
            return TomlString(token.span, style)
        if token.kind is TokenKind.LBRACKET:
            return self._parse_array()
        if token.kind is TokenKind.LBRACE:
            return self._parse_inline_table()
        if token.kind is TokenKind.BARE:
            return self._parse_scalar()
        raise TomlLexError(
            LexFailure.INVALID_STATEMENT, f"value token {token.kind.value} at {token.span.start}"
        )

    def _is_space_separated_datetime(self, raw: str) -> bool:
        space = self._peek()
        if space is None or space.kind is not TokenKind.WHITESPACE:
            return False
        if self.text[space.span.start : space.span.end] != _SPACE_CHAR:
            return False
        second_index = self.index + 1
        if second_index >= len(self.tokens):
            return False
        second = self.tokens[second_index]
        if second.kind is not TokenKind.BARE or second.span.start != space.span.end:
            return False
        end = self._scalar_end(second.span.end, second_index + 1)
        candidate = f"{raw} {self.text[second.span.start : end]}"
        try:
            tomllib.loads(f"v = {candidate}")
        except tomllib.TOMLDecodeError:
            return False
        return True

    def _scalar_end(self, start: int, index: int) -> int:
        end = start
        while index < len(self.tokens):
            token = self.tokens[index]
            if token.kind not in (TokenKind.BARE, TokenKind.DOT) or token.span.start != end:
                break
            end = token.span.end
            index += 1
        return end

    def _parse_scalar(self) -> TomlScalar:
        first = self._take()
        start, end = first.span.start, first.span.end
        while (token := self._peek()) is not None:
            if token.kind not in (TokenKind.BARE, TokenKind.DOT) or token.span.start != end:
                break
            self.index += 1
            end = token.span.end
        raw = self.text[start:end]
        if self._is_space_separated_datetime(raw):
            raise TomlLexError(LexFailure.SPACE_SEPARATED_DATETIME, raw)
        if not raw or any(not (char.isascii() and (char.isalnum() or char in _SCALAR_CHARS)) for char in raw):
            raise TomlLexError(LexFailure.INVALID_SCALAR, raw)
        try:
            tomllib.loads(f"v = {raw}")
        except tomllib.TOMLDecodeError as error:
            raise TomlLexError(LexFailure.INVALID_SCALAR, raw) from error
        return TomlScalar(TextSpan(start, end))

    def _parse_array(self) -> TomlArray:
        opening = self._take()
        items: list[TomlValue] = []
        while True:
            self._skip_trivia()
            token = self._peek()
            if token is None:
                raise TomlLexError(LexFailure.INVALID_ARRAY, "array missing closing bracket")
            if token.kind is TokenKind.RBRACKET:
                self.index += 1
                return TomlArray(tuple(items), TextSpan(opening.span.start, token.span.end))
            if token.kind is TokenKind.COMMA:
                raise TomlLexError(LexFailure.INVALID_ARRAY, f"unexpected comma at {token.span.start}")
            items.append(self._parse_value())
            while (sep := self._peek()) is not None and sep.kind in (
                TokenKind.WHITESPACE,
                TokenKind.NEWLINE,
                TokenKind.COMMENT,
            ):
                self.index += 1
            sep = self._peek()
            if sep is None:
                raise TomlLexError(LexFailure.INVALID_ARRAY, "array missing closing bracket")
            if sep.kind is TokenKind.COMMA:
                self.index += 1
                continue
            if sep.kind is TokenKind.RBRACKET:
                self.index += 1
                return TomlArray(tuple(items), TextSpan(opening.span.start, sep.span.end))
            raise TomlLexError(LexFailure.INVALID_ARRAY, f"expected comma at {sep.span.start}")

    def _parse_inline_table(self) -> TomlInlineTable:
        opening = self._take()
        entries: list[TomlKeyValue] = []
        after_comma = False
        while True:
            self._skip_space()
            token = self._peek()
            if token is None:
                raise TomlLexError(LexFailure.INVALID_INLINE_TABLE, "inline table missing closing brace")
            if token.kind in (TokenKind.NEWLINE, TokenKind.COMMENT):
                raise TomlLexError(
                    LexFailure.INLINE_TABLE_NEWLINE, f"newline inside inline table at {token.span.start}"
                )
            if token.kind is TokenKind.RBRACE:
                if after_comma:
                    raise TomlLexError(
                        LexFailure.INLINE_TABLE_TRAILING_COMMA, f"trailing comma before {token.span.start}"
                    )
                self.index += 1
                return TomlInlineTable(tuple(entries), TextSpan(opening.span.start, token.span.end))
            entries.append(self._parse_key_value(top_level=False, in_inline=True))
            after_comma = False
            self._skip_space()
            sep = self._peek()
            if sep is None:
                raise TomlLexError(LexFailure.INVALID_INLINE_TABLE, "inline table missing closing brace")
            if sep.kind in (TokenKind.NEWLINE, TokenKind.COMMENT):
                raise TomlLexError(
                    LexFailure.INLINE_TABLE_NEWLINE, f"newline inside inline table at {sep.span.start}"
                )
            if sep.kind is TokenKind.COMMA:
                self.index += 1
                after_comma = True
                continue
            if sep.kind is TokenKind.RBRACE:
                self.index += 1
                return TomlInlineTable(tuple(entries), TextSpan(opening.span.start, sep.span.end))
            raise TomlLexError(LexFailure.INVALID_INLINE_TABLE, f"expected comma at {sep.span.start}")


def _is_key_char(char: str) -> bool:
    return "a" <= char <= "z" or "A" <= char <= "Z" or "0" <= char <= "9" or char in "_-"


def parse_document(text: str) -> tuple[tuple[TomlToken, ...], tuple[TomlStatement, ...]]:
    """Return the token partition and parsed statements for one text."""
    tokens = lex_tokens(text)
    parser = _Parser(text, tokens)
    return tokens, parser.parse()
