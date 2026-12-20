"""Typed TOML parser closure: arrays in inline tables, datetimes, controls and failure arms."""

from __future__ import annotations

import tomllib

import pytest

from scripts.toml_document import (
    KeyPath,
    LexFailure,
    TextSpan,
    TomlArray,
    TomlInlineTable,
    TomlLexError,
    TomlString,
    TomlTableHeader,
    lex_toml,
)


def _assert_failure(text: str, failure: LexFailure, message: str | None = None) -> None:
    with pytest.raises(TomlLexError) as raised:
        lex_toml(text)
    error = raised.value
    assert error.failure is failure
    if message is not None:
        assert str(error) == message


def _string_slice(text: str) -> str:
    value = lex_toml(text).find(KeyPath(("value",)))[0].value
    assert isinstance(value, TomlString)
    return text[value.span.start : value.span.end]


@pytest.mark.parametrize("text", ['value = "abc', "value = 'abc"])
def test_unterminated_single_line_string_at_eof_is_typed(text: str) -> None:
    """Kills mutant L09: returning EOF as if an unterminated string had closed."""
    _assert_failure(text, LexFailure.UNTERMINATED_STRING, "unterminated string: string starting at 8")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("= 1\n", "invalid key: token equals at 0"),
        ("a$b = 1\n", "invalid key: a$b"),
        ("a.", "invalid key: expected key segment"),
        ('"""a""" = 1\n', "invalid key: multiline string is not a key"),
    ],
)
def test_invalid_key_forms_are_typed(text: str, message: str) -> None:
    """Kills mutants: skipping key-char or non-key-token validation."""
    _assert_failure(text, LexFailure.INVALID_KEY, message)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# bad\x01\n", "unexpected character: control char in comment at 5"),
        ("# bad\x7f\n", "unexpected character: control char in comment at 5"),
        ('value = "a\x01b"\n', "unexpected character: control char in string at 10"),
        ("value = 'a\x7fb'\n", "unexpected character: control char in string at 10"),
        ('value = """a\x01b"""\n', "unexpected character: control char in string at 12"),
        ("value = '''a\x7fb'''\n", "unexpected character: control char in string at 12"),
        ("value = \x7f\n", "unexpected character: character '\\x7f' at 8"),
    ],
)
def test_control_characters_in_comments_and_strings_are_refused(text: str, message: str) -> None:
    """Kills mutant: dropping U+007F from the shared control-character helper."""
    _assert_failure(text, LexFailure.UNEXPECTED_CHARACTER, message)


@pytest.mark.parametrize(
    "text",
    [
        'value = """a\rb"""\n',
        'value = """a \\\r b"""\n',
        'value = """a \\\n \rb"""\n',
    ],
)
def test_lone_carriage_returns_in_multiline_strings_are_refused(text: str) -> None:
    """Kills mutants: accepting a lone CR in content, after a backslash, or in trimmed space."""
    message = f"unexpected character: lone carriage return at {text.index(chr(13))}"
    _assert_failure(text, LexFailure.UNEXPECTED_CHARACTER, message)


def test_multiline_basic_line_ending_backslash_handles_crlf() -> None:
    """Kills mutant: advancing one character over a CRLF line-ending backslash."""
    text = 'value = """a \\\r\n  b"""\n'
    assert _string_slice(text) == '"""a \\\r\n  b"""'


def test_scalar_followed_by_trailing_space_at_eof_parses() -> None:
    """Kills mutant: refusing a scalar whose trailing whitespace reaches end of input."""
    value = lex_toml("value = 1 ").find(KeyPath(("value",)))[0].value
    assert value.span == TextSpan(8, 9)


@pytest.mark.parametrize(
    "text",
    [
        "value = { a = [\n  1,\n  2,\n] }\n",
        "value = { a = [ 1, # comment\n 2 ] }\n",
        "value = { a = [\n { b = 1 },\n] }\n",
        "value = { a = [], b = [1, 2] }\n",
        "value = { a = [1\n, 2] }\n",
        "value = { a = [1 # c\n] }\n",
    ],
)
def test_arrays_inside_inline_tables_allow_newlines_and_comments(text: str) -> None:
    """Kills mutant: applying inline-table entry newline refusal inside array values."""
    expected = tomllib.loads(text)
    value = lex_toml(text).find(KeyPath(("value",)))[0].value
    assert isinstance(value, TomlInlineTable)
    for entry in value.entries:
        key = entry.path.segments[0]
        if isinstance(entry.value, TomlArray):
            assert len(entry.value.items) == len(expected["value"][key])


@pytest.mark.parametrize(
    "text",
    [
        "value = { a = [1],\n b = 2 }\n",
        "value = { a =\n [1] }\n",
        "value = { a = [1]\n, b = 2 }\n",
        "value = { a = 1\n}\n",
        "value = { a = 1 # c\n}\n",
        "value = { # c\n a = 1 }\n",
    ],
)
def test_inline_table_entry_boundaries_still_refuse_newlines_and_comments(text: str) -> None:
    """Kills mutant: removing the inline-table entry-boundary newline rule."""
    with pytest.raises(tomllib.TOMLDecodeError):
        tomllib.loads(text)
    _assert_failure(text, LexFailure.INLINE_TABLE_NEWLINE)


@pytest.mark.parametrize(
    "text",
    [
        "value = 1979-05-27 07:32:00Z\n",
        "value = 1979-05-27 07:32:00\n",
        "value = 1979-05-27 07:32:00.999+07:00\n",
    ],
)
def test_space_separated_datetimes_are_typed_refused(text: str) -> None:
    """Kills mutant: letting a space-separated datetime fall through as a trailing token."""
    assert tomllib.loads(text) is not None
    _assert_failure(text, LexFailure.SPACE_SEPARATED_DATETIME, "space-separated datetime: 1979-05-27")


@pytest.mark.parametrize(
    "text",
    ["value = 1979-05-27  07:32:00\n", "value = 1979-05-27\t07:32:00\n", "value = 1 trailing\n"],
)
def test_non_datetime_trailing_tokens_are_statement_refusals(text: str) -> None:
    """Kills mutant: widening the space-datetime detector to any trailing token."""
    _assert_failure(text, LexFailure.INVALID_STATEMENT)


def test_multiline_basic_non_line_ending_escapes_continue_scanning() -> None:
    """Kills mutant: dropping the continue after a non-line-ending escape in a multiline string."""
    text = 'value = """a \\"q\\" \\u0041"""\n'
    assert _string_slice(text) == '"""a \\"q\\" \\u0041"""'


def test_array_table_header_sets_array_flag_and_line_span() -> None:
    """Kills mutant: never recognising a double-bracket array table header."""
    text = "[[items]]\nname = 1\n"
    document = lex_toml(text)
    header = next(statement for statement in document.statements if isinstance(statement, TomlTableHeader))
    assert header.array is True
    assert header.path == KeyPath(("items",))
    assert text[header.line_span.start : header.line_span.end] == "[[items]]\n"
    assert document.find(KeyPath(("items", "name")))[0].value.span == TextSpan(17, 18)


def test_no_trailing_newline_document_gets_a_line_span_for_its_last_statement() -> None:
    """Kills mutant: dropping the final line span when the text has no trailing newline."""
    text = "value = 1"
    kv = lex_toml(text).find(KeyPath(("value",)))[0]
    assert text[kv.line_span.start : kv.line_span.end] == text
    assert kv.value.span == TextSpan(text.index("1"), len(text))


def test_empty_inline_table_parses_as_an_empty_entry_list() -> None:
    """Kills mutant: losing the empty-inline-table close path."""
    text = "value = {}\n"
    value = lex_toml(text).find(KeyPath(("value",)))[0].value
    assert isinstance(value, TomlInlineTable)
    assert value.entries == ()
    assert text[value.span.start : value.span.end] == "{}"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[a", "invalid statement: unexpected end of document"),
        ("[a b]\n", "invalid statement: table header missing closing bracket"),
        ("[[a]\n", "invalid statement: array table header missing closing ]]"),
        ("value = }\n", "invalid statement: value token rbrace at 8"),
        ("value = a?b\n", "invalid scalar: a?b"),
        ("value = [1,\n", "invalid array element: array missing closing bracket"),
        ("value = [1", "invalid array element: array missing closing bracket"),
        ("value = {", "invalid inline table entry: inline table missing closing brace"),
        ("value = { a = 1", "invalid inline table entry: inline table missing closing brace"),
    ],
)
def test_parser_structural_failure_arms_are_typed(text: str, message: str) -> None:
    """Kills mutants: leaving parser failure tokens untyped or misclassified."""
    with pytest.raises(TomlLexError) as raised:
        lex_toml(text)
    assert str(raised.value) == message
