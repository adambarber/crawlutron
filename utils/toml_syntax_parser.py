"""Typed TOML scanner and statement parser that produces a TomlDocument."""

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

_PUNCTUATION = {
    "=": TokenKind.EQUALS,
    ".": TokenKind.DOT,
    ",": TokenKind.COMMA,
    "[": TokenKind.LBRACKET,
    "]": TokenKind.RBRACKET,
    "{": TokenKind.LBRACE,
    "}": TokenKind.RBRACE,
}
_DELIMITERS = ("", " ", "\t", "\r", "\n", "#", "=", ".", ",", "[", "]", "{", "}", '"', "'")
_SIMPLE_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}
_VERSION_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.!+*-"


def _char(text: str, index: int) -> str:
    return text[index] if index < len(text) else ""


def _skip_horizontal(text: str, index: int) -> int:
    while _char(text, index) in (" ", "\t"):
        index += 1
    return index


def _hex_value(text: str, start: int, width: int) -> int:
    digits = text[start : start + width]
    if len(digits) != width or any(char not in "0123456789abcdefABCDEF" for char in digits):
        raise TomlLexError(LexFailure.INVALID_UNICODE_ESCAPE, f"expected {width} hex digits at {start}")
    return int(digits, 16)


def _decode_basic_content(content: str, error: LexFailure) -> str:
    out: list[str] = []
    index = 0
    while index < len(content):
        if content[index] != "\\":
            out.append(content[index])
            index += 1
            continue
        char = _char(content, index + 1)
        if char in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[char])
            index += 2
        elif char in ("u", "U"):
            width = 4 if char == "u" else 8
            code = _hex_value(content, index + 2, width)
            if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                raise TomlLexError(error, f"codepoint {code:#x}")
            out.append(chr(code))
            index += 2 + width
        else:
            raise TomlLexError(error, f"backslash escape at {index}")
    return "".join(out)


class _Lexer:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens: list[TomlToken] = []
        self.position = 0

    def _emit(self, kind: TokenKind, end: int) -> None:
        self.tokens.append(TomlToken(kind, TextSpan(self.position, end)))
        self.position = end

    def run(self) -> tuple[TomlToken, ...]:
        while self.position < len(self.text):
            self._lex_one()
        cursor = 0
        for token in self.tokens:
            if token.span.start != cursor or token.span.end < token.span.start:
                raise TomlLexError(LexFailure.INVALID_STATEMENT, "token stream is not contiguous")
            cursor = token.span.end
        if cursor != len(self.text):
            raise TomlLexError(LexFailure.INVALID_STATEMENT, "token stream does not cover the text")
        return tuple(self.tokens)

    def _lex_one(self) -> None:
        char = self.text[self.position]
        if char in " \t":
            end = self.position + 1
            while _char(self.text, end) in (" ", "\t"):
                end += 1
            self._emit(TokenKind.WHITESPACE, end)
        elif char == "\n":
            self._emit(TokenKind.NEWLINE, self.position + 1)
        elif char == "\r":
            if _char(self.text, self.position + 1) != "\n":
                raise TomlLexError(
                    LexFailure.UNEXPECTED_CHARACTER, f"lone carriage return at {self.position}"
                )
            self._emit(TokenKind.NEWLINE, self.position + 2)
        elif char == "#":
            end = self.position + 1
            while _char(self.text, end) not in ("", "\n", "\r"):
                if ord(self.text[end]) < 0x20 and self.text[end] != "\t":
                    raise TomlLexError(LexFailure.UNEXPECTED_CHARACTER, f"control char in comment at {end}")
                end += 1
            self._emit(TokenKind.COMMENT, end)
        elif char in "\"'":
            self._emit(TokenKind.STRING, self._string_end(self.position))
        elif char in _PUNCTUATION:
            self._emit(_PUNCTUATION[char], self.position + 1)
        elif ord(char) >= 0x20 and char != "\x7f":
            end = self.position + 1
            while _char(self.text, end) not in _DELIMITERS:
                end += 1
            self._emit(TokenKind.BARE, end)
        else:
            raise TomlLexError(LexFailure.UNEXPECTED_CHARACTER, f"character {char!r} at {self.position}")

    def _string_end(self, start: int) -> int:
        quote = self.text[start]
        if _char(self.text, start + 1) == quote and _char(self.text, start + 2) == quote:
            return self._multiline_end(start + 3, quote, start)
        end = start + 1
        while True:
            if end >= len(self.text):
                raise TomlLexError(LexFailure.UNTERMINATED_STRING, f"string starting at {start}")
            char = self.text[end]
            if char == quote:
                return end + 1
            if char in ("\n", "\r"):
                raise TomlLexError(LexFailure.UNTERMINATED_STRING, f"newline in string at {end}")
            if ord(char) < 0x20 and char != "\t":
                raise TomlLexError(LexFailure.UNEXPECTED_CHARACTER, f"control char in string at {end}")
            if quote == '"' and char == "\\":
                end = self._escape_end(end + 1, multi=False)
            else:
                end += 1

    def _escape_end(self, escape_start: int, *, multi: bool) -> int:
        char = _char(self.text, escape_start)
        if char in _SIMPLE_ESCAPES:
            return escape_start + 1
        if char in ("u", "U"):
            width = 4 if char == "u" else 8
            code = _hex_value(self.text, escape_start + 1, width)
            if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                raise TomlLexError(LexFailure.INVALID_UNICODE_ESCAPE, f"codepoint {code:#x}")
            return escape_start + 1 + width
        if multi:
            probe = _skip_horizontal(self.text, escape_start)
            if _char(self.text, probe) in ("\n", "\r"):
                return probe
        raise TomlLexError(LexFailure.INVALID_ESCAPE, f"backslash escape at {escape_start - 1}")

    def _multiline_end(self, end: int, quote: str, start: int) -> int:
        while end < len(self.text):
            char = self.text[end]
            if char == quote:
                run = end
                while _char(self.text, run) == quote:
                    run += 1
                width = run - end
                if width >= 6:
                    raise TomlLexError(LexFailure.MULTILINE_QUOTE_RUN, f"quote run at {end}")
                if width >= 3:
                    return end + width
                end = run
                continue
            if char == "\r" and _char(self.text, end + 1) != "\n":
                raise TomlLexError(LexFailure.UNEXPECTED_CHARACTER, f"lone carriage return at {end}")
            if char == "\\":
                if quote == "'":
                    end += 1
                    continue
                next_end = self._escape_end(end + 1, multi=True)
                if _char(self.text, end + 1) in (" ", "\t", "\n", "\r"):
                    probe = _skip_horizontal(self.text, end + 1)
                    if _char(self.text, probe) in ("\n", "\r"):
                        end = probe + (2 if _char(self.text, probe) == "\r" else 1)
                        while _char(self.text, end) in (" ", "\t", "\n", "\r"):
                            if self.text[end] == "\r" and _char(self.text, end + 1) != "\n":
                                raise TomlLexError(
                                    LexFailure.UNEXPECTED_CHARACTER, f"lone carriage return at {end}"
                                )
                            end += 1
                        continue
                end = next_end
                continue
            if ord(char) < 0x20 and char not in ("\t", "\n", "\r"):
                raise TomlLexError(LexFailure.UNEXPECTED_CHARACTER, f"control char in string at {end}")
            end += 1
        raise TomlLexError(LexFailure.UNTERMINATED_STRING, f"multiline string starting at {start}")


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
        if last >= len(self.ends):
            last = len(self.ends) - 1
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
                return _decode_basic_content(raw[1:-1], LexFailure.INVALID_KEY), token.span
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
        value = self._parse_value(in_inline=in_inline)
        if top_level:
            self._statement_tail()
            absolute = self.table.child(*key_path.segments) if self.table.segments else key_path
            line_span = self._line_span(key_span.start, value.span.end)
            statement = TomlKeyValue(absolute, key_span, value, line_span)
            self.statements.append(statement)
            return statement
        return TomlKeyValue(key_path, key_span, value, TextSpan(key_span.start, value.span.end))

    def _parse_value(self, *, in_inline: bool) -> TomlValue:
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
            return self._parse_array(in_inline=in_inline)
        if token.kind is TokenKind.LBRACE:
            return self._parse_inline_table()
        if token.kind is TokenKind.BARE:
            return self._parse_scalar()
        raise TomlLexError(
            LexFailure.INVALID_STATEMENT, f"value token {token.kind.value} at {token.span.start}"
        )

    def _parse_scalar(self) -> TomlScalar:
        first = self._take()
        start, end = first.span.start, first.span.end
        while (token := self._peek()) is not None:
            if token.kind not in (TokenKind.BARE, TokenKind.DOT) or token.span.start != end:
                break
            self.index += 1
            end = token.span.end
        raw = self.text[start:end]
        if not raw or any(not (char.isascii() and (char.isalnum() or char in "+-_.:")) for char in raw):
            raise TomlLexError(LexFailure.INVALID_SCALAR, raw)
        try:
            parsed = tomllib.loads(f"v = {raw}")
        except tomllib.TOMLDecodeError as error:
            raise TomlLexError(LexFailure.INVALID_SCALAR, raw) from error
        if "v" not in parsed:
            raise TomlLexError(LexFailure.INVALID_SCALAR, raw)
        return TomlScalar(TextSpan(start, end))

    def _parse_array(self, *, in_inline: bool) -> TomlArray:
        opening = self._take()
        items: list[TomlValue] = []
        while True:
            if in_inline:
                self._skip_space()
                token = self._peek()
                if token is not None and token.kind in (TokenKind.NEWLINE, TokenKind.COMMENT):
                    raise TomlLexError(
                        LexFailure.INLINE_TABLE_NEWLINE, f"newline inside inline table at {token.span.start}"
                    )
            else:
                self._skip_trivia()
            token = self._peek()
            if token is None:
                raise TomlLexError(LexFailure.INVALID_ARRAY, "array missing closing bracket")
            if token.kind is TokenKind.RBRACKET:
                self.index += 1
                return TomlArray(tuple(items), TextSpan(opening.span.start, token.span.end))
            if token.kind is TokenKind.COMMA:
                raise TomlLexError(LexFailure.INVALID_ARRAY, f"unexpected comma at {token.span.start}")
            items.append(self._parse_value(in_inline=in_inline))
            while (sep := self._peek()) is not None and (
                sep.kind is TokenKind.WHITESPACE
                or (not in_inline and sep.kind in (TokenKind.NEWLINE, TokenKind.COMMENT))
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
        expects_entry = True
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
            if not expects_entry:
                raise TomlLexError(LexFailure.INVALID_INLINE_TABLE, f"missing comma at {token.span.start}")
            entries.append(self._parse_key_value(top_level=False, in_inline=True))
            expects_entry = False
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
                expects_entry = True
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
    tokens = _Lexer(text).run()
    parser = _Parser(text, tokens)
    return tokens, parser.parse()
