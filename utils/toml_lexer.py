"""Typed TOML lexer: tokenizes text into contiguous spans and validates literals."""

from __future__ import annotations

from utils.toml_document_model import (
    LexFailure,
    TextSpan,
    TokenKind,
    TomlLexError,
    TomlToken,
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


def _is_forbidden_control(char: str, *, multiline: bool) -> bool:
    """Whether a raw character is a TOML-forbidden control code point."""
    if char == "\x7f":
        return True
    if char == "\t" or (multiline and char in ("\n", "\r")):
        return False
    return ord(char) < 0x20


def decode_basic_content(content: str) -> str:
    """Decode a lexer-validated basic-string interior to its code points."""
    out: list[str] = []
    index = 0
    while index < len(content):
        char = content[index]
        if char != "\\":
            out.append(char)
            index += 1
            continue
        escape = content[index + 1]
        if escape in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[escape])
            index += 2
            continue
        width = 4 if escape == "u" else 8
        out.append(chr(_hex_value(content, index + 2, width)))
        index += 2 + width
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
                if _is_forbidden_control(self.text[end], multiline=False):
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
            if _is_forbidden_control(char, multiline=False):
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
                        if self.text[probe] == "\r":
                            if _char(self.text, probe + 1) != "\n":
                                raise TomlLexError(
                                    LexFailure.UNEXPECTED_CHARACTER, f"lone carriage return at {probe}"
                                )
                            end = probe + 2
                        else:
                            end = probe + 1
                        while _char(self.text, end) in (" ", "\t", "\n", "\r"):
                            if self.text[end] == "\r" and _char(self.text, end + 1) != "\n":
                                raise TomlLexError(
                                    LexFailure.UNEXPECTED_CHARACTER, f"lone carriage return at {end}"
                                )
                            end += 1
                        continue
                end = next_end
                continue
            if _is_forbidden_control(char, multiline=True):
                raise TomlLexError(LexFailure.UNEXPECTED_CHARACTER, f"control char in string at {end}")
            end += 1
        raise TomlLexError(LexFailure.UNTERMINATED_STRING, f"multiline string starting at {start}")


def lex_tokens(text: str) -> tuple[TomlToken, ...]:
    """Return the contiguous token partition of ``text``."""
    return _Lexer(text).run()
