"""Typed TOML document model: lexer spans, failures, edits and preservation oracle."""

from __future__ import annotations

from typing import SupportsIndex

import pytest

from scripts.toml_document import (
    KeyPath,
    LexFailure,
    StringStyle,
    TextEdit,
    TextSpan,
    TomlArray,
    TomlInlineTable,
    TomlLexError,
    TomlScalar,
    TomlString,
    TomlTableHeader,
    TomlToken,
    apply_edits,
    assert_preserved,
    lex_toml,
)

PATH = KeyPath(("project", "dependencies"))


_SpanItem = TomlToken | TomlString | TomlScalar | TomlArray | TomlInlineTable


def _slice(text: str, item: _SpanItem) -> str:
    return text[item.span.start : item.span.end]


def test_token_slices_partition_the_whole_text_with_comments_strings_and_crlf() -> None:
    """Kills mutant: dropping whitespace/comment tokens so the partition loses bytes."""
    text = (
        "# header\r\n"
        "[project]\r\n"
        'name = "sample"\r\n'
        "literal = 'a # not comment'\r\n"
        'multi = """\r\nline\r\n"""\r\n'
        "numbers = [1, 2.5, true]\r\n"
        "inline = { a = 1, b = 'x' }\r\n"
    )
    document = lex_toml(text)
    assert "".join(_slice(text, token) for token in document.tokens) == text
    assert [token.kind.value for token in document.tokens if token.kind.value == "newline"] == ["newline"] * 7


def test_multiline_basic_line_ending_backslash_trims_per_character() -> None:
    """Kills mutant: treating a line-ending backslash as an ordinary two-char escape."""
    text = 'value = """line one \\\n   \n  joined"""\n'
    document = lex_toml(text)
    kv = document.find(KeyPath(("value",)))[0]
    assert isinstance(kv.value, TomlString)
    assert kv.value.style is StringStyle.MULTILINE_BASIC
    assert _slice(text, kv.value) == '"""line one \\\n   \n  joined"""'


def test_multiline_basic_line_ending_backslash_skips_horizontal_whitespace() -> None:
    """Kills mutant: skipping the horizontal whitespace scan after a line-ending backslash."""
    text = 'value = """line one \\  \t\n  joined"""\n'
    document = lex_toml(text)
    kv = document.find(KeyPath(("value",)))[0]
    assert _slice(text, kv.value) == text.split(" = ", 1)[1].rstrip("\n")


def test_multiline_basic_closes_at_column_zero() -> None:
    """Kills mutant: requiring content before the closing triple quote."""
    text = 'value = """\n"""\n'
    kv = lex_toml(text).find(KeyPath(("value",)))[0]
    assert _slice(text, kv.value) == '"""\n"""'


def _assert_string_value(text: str, style: StringStyle, literal: str) -> None:
    document = lex_toml(text)
    value = document.find(KeyPath(("value",)))[0].value
    assert isinstance(value, TomlString)
    assert value.style is style
    assert _slice(document.text, value) == literal


@pytest.mark.parametrize(
    ("literal", "style"),
    [
        ('"""abc"""', StringStyle.MULTILINE_BASIC),
        ('"""abc""""', StringStyle.MULTILINE_BASIC),
        ('"""abc"""""', StringStyle.MULTILINE_BASIC),
        ("'''abc'''", StringStyle.MULTILINE_LITERAL),
        ("'''abc''''", StringStyle.MULTILINE_LITERAL),
        ("'''abc'''''", StringStyle.MULTILINE_LITERAL),
    ],
)
def test_multiline_quote_runs_three_four_and_five_close_cleanly(literal: str, style: StringStyle) -> None:
    """Kills mutant: mishandling quote runs of four or five as unterminated strings."""
    _assert_string_value(f"value = {literal}\n", style, literal)


@pytest.mark.parametrize("run", ['"""abc""""""', "'''abc''''''"])
def test_multiline_quote_run_of_six_fails_typed(run: str) -> None:
    """Kills mutant: accepting a six-quote run instead of failing closed."""
    with pytest.raises(TomlLexError) as raised:
        lex_toml(f"value = {run}\n")
    assert raised.value.failure is LexFailure.MULTILINE_QUOTE_RUN


def test_multiline_literal_backslash_is_ordinary_content() -> None:
    """Kills mutant: applying basic-string trim/escape rules to multiline literals."""
    for literal in ("'''line\\'''", "'''line\\" + chr(10) + "next'''"):
        _assert_string_value(f"value = {literal}\n", StringStyle.MULTILINE_LITERAL, literal)


def test_basic_escapes_decode_into_keys_and_values() -> None:
    """Kills mutant: decoding quoted escapes by stripping quotes only."""
    text = '"\\u0061\\U00000062" = 1\n"a\\tb\\n" = "tab\\tquote\\"line\\n\\\\"\n'
    document = lex_toml(text)
    assert isinstance(document.find(KeyPath(("ab",)))[0].value, TomlScalar)
    kv = document.find(KeyPath(("a\tb\n",)))[0]
    assert isinstance(kv.value, TomlString)
    assert kv.value.style is StringStyle.BASIC
    assert _slice(text, kv.value) == '"tab\\tquote\\"line\\n\\\\"'


@pytest.mark.parametrize(
    ("literal", "failure"),
    [
        ('"bad\\x"', LexFailure.INVALID_ESCAPE),
        ('"bad\\u12"', LexFailure.INVALID_UNICODE_ESCAPE),
        ('"bad\\U00110000"', LexFailure.INVALID_UNICODE_ESCAPE),
        ('"bad\\uD800"', LexFailure.INVALID_UNICODE_ESCAPE),
    ],
)
def test_decode_errors_fail_closed_with_typed_failure(literal: str, failure: LexFailure) -> None:
    """Kills mutant: letting malformed escapes escape as untyped errors."""
    with pytest.raises(TomlLexError) as raised:
        lex_toml(f"value = {literal}\n")
    assert raised.value.failure is failure


@pytest.mark.parametrize(
    ("text", "failure"),
    [
        ('value = "unterminated\n', LexFailure.UNTERMINATED_STRING),
        ("value = 'unterminated\n", LexFailure.UNTERMINATED_STRING),
        ('value = """unterminated\n', LexFailure.UNTERMINATED_STRING),
        ("value = '''unterminated\n", LexFailure.UNTERMINATED_STRING),
        ("value = { a = 1,\n b = 2 }\n", LexFailure.INLINE_TABLE_NEWLINE),
        ("value = { a = 1, }\n", LexFailure.INLINE_TABLE_TRAILING_COMMA),
        ("value = [1,,2]\n", LexFailure.INVALID_ARRAY),
        ("value = [1 2]\n", LexFailure.INVALID_ARRAY),
        ("value = { a = 1 b = 2 }\n", LexFailure.INVALID_INLINE_TABLE),
        ("value = bogus\n", LexFailure.INVALID_SCALAR),
        ("value = 1.2.3\n", LexFailure.INVALID_SCALAR),
        ("bad key = 1\n", LexFailure.MISSING_EQUALS),
        ("a$b = 1\n", LexFailure.INVALID_KEY),
        ("value =\n", LexFailure.MISSING_VALUE),
        ("value = [1, 2] trailing\n", LexFailure.INVALID_STATEMENT),
        ("value = 1\r2\n", LexFailure.UNEXPECTED_CHARACTER),
    ],
)
def test_lexer_failures_are_typed(text: str, failure: LexFailure) -> None:
    """Kills mutant: returning a partial document for unmodellable input."""
    with pytest.raises(TomlLexError) as raised:
        lex_toml(text)
    assert raised.value.failure is failure


def test_dotted_and_quoted_keys_decode_and_query() -> None:
    """Kills mutant: keeping quotes/dots inside one raw key segment."""
    text = '[project]\n"a\\u0062" = 1\nurls.Homepage = 2\n'
    document = lex_toml(text)
    root = KeyPath(("project",))
    path = root.child("urls", "Homepage")
    assert path == KeyPath(("project", "urls", "Homepage"))
    assert path.starts_with(KeyPath(("project", "urls")))
    assert not root.starts_with(path)
    kv = document.find(KeyPath(("project", "ab")))[0]
    assert kv.kind.value == "key_value"
    assert kv.key_span.end - kv.key_span.start == len('"a\\u0062"')
    dotted = document.find(path)[0]
    assert dotted.key_span.end - dotted.key_span.start == len("urls.Homepage")
    assert sorted(statement.kind.value for statement in document.statements) == [
        "key_value",
        "key_value",
        "table_header",
    ]


def test_arrays_allow_multiline_comments_and_trailing_comma_and_expose_item_spans() -> None:
    """Kills mutant: stopping an array at the first newline or comment."""
    text = (
        "[project]\n"
        "dependencies = [ # first\n"
        '  "sample-core>=0.1.0",\n'
        "  # middle\n"
        "  'sample-extract==0.2.0',\n"
        "]\n"
    )
    kv = lex_toml(text).find(PATH)[0]
    assert isinstance(kv.value, TomlArray)
    assert len(kv.value.items) == 2
    assert all(isinstance(item, TomlString) for item in kv.value.items)
    assert _slice(text, kv.value.items[0]) == '"sample-core>=0.1.0"'
    assert _slice(text, kv.value.items[1]) == "'sample-extract==0.2.0'"


def test_inline_table_entries_and_array_forms_parse_without_newlines() -> None:
    """Kills mutant: accepting newlines/trailing commas inside an inline table."""
    text = "value = { a = 1, b = ['x', 'y'], nested = { c = true } }\n"
    kv = lex_toml(text).find(KeyPath(("value",)))[0]
    assert isinstance(kv.value, TomlInlineTable)
    assert [entry.path.segments for entry in kv.value.entries] == [
        ("a",),
        ("b",),
        ("nested",),
    ]
    assert isinstance(kv.value.entries[1].value, TomlArray)
    assert isinstance(kv.value.entries[2].value, TomlInlineTable)
    assert isinstance(kv.value.entries[0].value, TomlScalar)


def test_simple_scalars_and_quoted_key_with_literal_and_basic_forms() -> None:
    """Kills mutant: rejecting valid scalar shapes or keeping literal key quotes."""
    text = "'a.b' = [true, 1, 2.5, 1979-05-27T07:32:00Z, -inf]\nplain = \"hello\"\nraw = 'hello\\n'\n"
    document = lex_toml(text)
    assert document.find(KeyPath(("a.b",)))[0].value.__class__ is TomlArray
    assert _slice(text, document.find(KeyPath(("raw",)))[0].value) == "'hello\\n'"


def test_table_region_covers_header_and_owned_statement_lines_only() -> None:
    """Kills mutant: truncating at header, keeping inter-key comments out, or overreaching."""
    text = (
        "[project.urls]\nHomepage = 'x'\n# inter-key note\nIssues = 'y'\n"
        "# next table lead\n\n[project.scripts]\nmain = 'm'\n"
    )
    document = lex_toml(text)
    header = next(statement for statement in document.statements if isinstance(statement, TomlTableHeader))
    region = document.table_region(header)
    assert (
        text[region.start : region.end] == "[project.urls]\nHomepage = 'x'\n# inter-key note\nIssues = 'y'\n"
    )
    assert document.key_value_spans(KeyPath(("project", "urls", "Homepage"))) == (
        TextSpan(text.index("Homepage"), text.index("# inter-key")),
    )
    assert len(document.descendants(KeyPath(("project", "urls")))) == 3


def test_assert_preserved_table_region_keeps_next_table_lead_comment_outside() -> None:
    """Kills mutant T01: table_region swallowing the next table's lead comment into owned bytes."""
    owned = (KeyPath(("project", "urls")),)
    original = '[project.urls]\nHomepage = "x"\n\n# lead for next table\n[project.scripts]\nmain = "m"\n'
    preserved = '[project.urls]\nHomepage = "y"\n\n# lead for next table\n[project.scripts]\nmain = "m"\n'
    assert_preserved(original, preserved, owned, "doc")
    dropped_lead = '[project.urls]\nHomepage = "y"\n[project.scripts]\nmain = "m"\n'
    with pytest.raises(ValueError, match="bytes outside owned spans changed"):
        assert_preserved(original, dropped_lead, owned, "doc")


def test_apply_edits_same_position_double_insert_is_deterministic_order() -> None:
    """Kills mutant: unstable sort turning same-offset insertions nondeterministic."""
    edits = [TextEdit(TextSpan(2, 2), "B"), TextEdit(TextSpan(2, 2), "A")]
    assert apply_edits("xyz", edits, "doc") == "xyBAz"
    assert apply_edits("xyz", edits, "doc") == "xyBAz"


def test_apply_edits_insertion_folds_before_and_after_replacements() -> None:
    """Kills mutant: dropping an insertion at a replacement boundary."""
    edits = [
        TextEdit(TextSpan(1, 2), "R"),
        TextEdit(TextSpan(1, 1), "<"),
        TextEdit(TextSpan(2, 2), ">"),
    ]
    assert apply_edits("abcd", edits, "doc") == "a<R>cd"


def test_apply_edits_unicode_offsets_are_code_points() -> None:
    """Kills mutant: byte or UTF-16 offset indexing."""
    edits = [TextEdit(TextSpan(1, 2), "X")]
    assert apply_edits("😀abc", edits, "doc") == "😀Xbc"


@pytest.mark.parametrize(
    ("edits", "message"),
    [
        ([TextEdit(TextSpan(-1, 1), "x")], "doc: edit span (-1, 1) is out of bounds for text length 3"),
        ([TextEdit(TextSpan(2, 4), "x")], "doc: edit span (2, 4) is out of bounds for text length 3"),
        ([TextEdit(TextSpan(2, 1), "x")], "doc: edit span (2, 1) is out of bounds for text length 3"),
        (
            [TextEdit(TextSpan(0, 3), "R"), TextEdit(TextSpan(2, 2), "I")],
            "doc: insertion at 2 falls inside an earlier edit ending at 3",
        ),
        (
            [TextEdit(TextSpan(0, 2), "A"), TextEdit(TextSpan(1, 3), "B")],
            "doc: edit (1, 3) overlaps an earlier edit ending at 2",
        ),
    ],
)
def test_apply_edits_refuses_bounds_inner_insertion_and_overlap_exactly(
    edits: list[TextEdit], message: str
) -> None:
    """Kills mutant: applying overlapping edits sequentially through stale offsets."""
    with pytest.raises(ValueError) as raised:
        apply_edits("abc", edits, "doc")
    assert str(raised.value) == message


def test_assert_preserved_accepts_owned_change_and_refuses_bool_int_swap() -> None:
    """Kills mutant: comparing parsed values with == where bool equals int."""
    owned = (KeyPath(("project", "classifiers")),)
    original = '[project]\nflag = 1\nclassifiers = ["a"]\n# keep\n[tool]\nx = 2\n'
    rendered = '[project]\nflag = 1\nclassifiers = ["b", "c"]\n# keep\n[tool]\nx = 2\n'
    assert_preserved(original, rendered, owned, "doc")
    swapped = '[project]\nflag = true\nclassifiers = ["a"]\n# keep\n[tool]\nx = 2\n'
    with pytest.raises(ValueError, match="non-owned project.flag changed type int -> bool"):
        assert_preserved(original, swapped, owned, "doc")


def test_assert_preserved_refuses_comment_or_crlf_outside_owned_spans() -> None:
    """Kills mutant: regenerating the whole document and losing outside bytes."""
    owned = (KeyPath(("project", "classifiers")),)
    original = '[project]\r\nclassifiers = ["a"]\r\n# keep\r\n[tool]\r\nx = 2\r\n'
    rendered = '[project]\r\nclassifiers = ["a"]\r\n# changed\r\n[tool]\r\nx = 2\r\n'
    with pytest.raises(ValueError, match="bytes outside owned spans changed"):
        assert_preserved(original, rendered, owned, "doc")
    outside_crlf = '[project]\nclassifiers = ["a"]\n# keep\n[tool]\nx = 2\n'
    with pytest.raises(ValueError, match="bytes outside owned spans changed"):
        assert_preserved(original, outside_crlf, owned, "doc")


def test_assert_preserved_refuses_missing_added_keys_and_list_length_change() -> None:
    """Kills mutants: dropping the dict-key or list-length preservation guards."""
    owned = (KeyPath(("project", "classifiers")),)
    original = '[project]\nclassifiers = ["a"]\n[tool]\nx = 2\nlist = [1, 2]\n'
    missing = '[project]\nclassifiers = ["a"]\n[tool]\nlist = [1, 2]\n'
    added = '[project]\nclassifiers = ["a"]\n[tool]\nx = 2\ny = 3\nlist = [1, 2]\n'
    shorter = '[project]\nclassifiers = ["a"]\n[tool]\nx = 2\nlist = [1]\n'
    with pytest.raises(ValueError, match="non-owned tool keys changed"):
        assert_preserved(original, missing, owned, "doc")
    with pytest.raises(ValueError, match="non-owned tool keys changed"):
        assert_preserved(original, added, owned, "doc")
    with pytest.raises(ValueError, match="non-owned tool.list length changed"):
        assert_preserved(original, shorter, owned, "doc")


def test_assert_preserved_refuses_non_owned_value_and_invalid_rendered_toml() -> None:
    """Kills mutant: trusting a rendered document with a changed tool table or bad syntax."""
    owned = (KeyPath(("project", "classifiers")),)
    original = '[project]\nclassifiers = ["a"]\n[tool]\nx = 2\n'
    changed = '[project]\nclassifiers = ["a"]\n[tool]\nx = 3\n'
    with pytest.raises(ValueError, match="non-owned tool.x changed value"):
        assert_preserved(original, changed, owned, "doc")
    broken_lex = "[project\n"
    with pytest.raises(ValueError) as raised:
        assert_preserved(original, broken_lex, owned, "doc")
    assert type(raised.value) is ValueError
    assert str(raised.value) == (
        "doc: not valid TOML: invalid statement: table header missing closing bracket"
    )
    with pytest.raises(ValueError, match="non-owned tool.list.1 changed value"):
        assert_preserved(
            '[project]\nclassifiers = ["a"]\n[tool]\nlist = [1, 2]\n',
            '[project]\nclassifiers = ["a"]\n[tool]\nlist = [1, 3]\n',
            owned,
            "doc",
        )
    with pytest.raises(ValueError) as duplicate:
        assert_preserved("x = 1\n", "x = 1\nx = 2\n", (), "doc")
    assert type(duplicate.value) is ValueError
    assert str(duplicate.value).startswith("doc: not valid TOML:")


class _CountingStr(str):
    """A str that counts every indexed and sliced character access."""

    def __init__(self, value: str) -> None:
        super().__init__()
        self.work = 0

    def __getitem__(self, item: SupportsIndex | slice) -> str:
        result = super().__getitem__(item)
        self.work += len(result) if isinstance(item, slice) else 1
        return result


def _scaling_text(rows: int) -> str:
    lines = ["[section]\n"]
    for index in range(rows):
        lines.append(f'key{index} = "value-{index} \\u0041"\n')
    return "".join(lines)


def test_lexer_work_grows_linearly_on_doubled_input() -> None:
    """Kills mutant: rescanning from the start on each token producing quadratic work."""
    small = _CountingStr(_scaling_text(400))
    large = _CountingStr(_scaling_text(800))
    lex_toml(small)
    lex_toml(large)
    ratio = large.work / max(small.work, 1)
    assert ratio < 3.0, f"work scaled superlinearly: {small.work} -> {large.work} (ratio {ratio:.2f})"
