"""Ownership model rows for EOF boundary spans and appended-block seam grants."""

from __future__ import annotations

import pytest

from scripts.toml_document import (
    EditOwnership,
    KeyPath,
    TextEdit,
    TextSpan,
    apply_edits,
    assert_preserved,
    lex_toml,
)
from utils.text_lines import LineEnding, LineRecord, line_ending_of, split_line_records

BLOCK = '[project.urls]\nHomepage = "https://example.invalid/sample"\n'
BLOCK_CRLF = BLOCK.replace("\n", "\r\n")
URLS = KeyPath(("project", "urls"))
_TEST_DOCUMENT = "[project]\nx = 1\ny = 2\n"


def test_line_records_split_only_on_newline_and_keep_lone_cr_and_unicode_separators() -> None:
    """Kills mutant M-EOF-SPLITLINES: splitlines() splitting on lone CR, U+2028 and U+0085."""
    text = "one\r\ntwo\rthree\u2028four\u0085five"
    records = split_line_records(text)
    assert records == (
        LineRecord("one", LineEnding.CRLF),
        LineRecord("two\rthree\u2028four\u0085five", None),
    )
    restored = "".join(
        record.content if record.ending is None else record.content + record.ending.text for record in records
    )
    assert restored == text
    assert line_ending_of(text) is LineEnding.CRLF
    assert line_ending_of("no terminator") is LineEnding.LF
    assert line_ending_of("\nlead") is LineEnding.LF
    assert split_line_records("") == ()


def test_document_line_ending_reads_the_first_structural_newline_token() -> None:
    """Kills mutant M-EOF-CRLF: guessing line ending from raw text or the last line."""
    assert lex_toml("[project]\nx = 1\n").line_ending is LineEnding.LF
    assert lex_toml("[project]\r\nx = 1\r\n").line_ending is LineEnding.CRLF
    assert lex_toml("[project]").line_ending is LineEnding.LF
    multiline_first = 'value = """a\nb"""\r\n'
    assert lex_toml(multiline_first).line_ending is LineEnding.CRLF


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[project]\nx = 1\n", BLOCK),
        ("[project]\nx = 1", "\n" + BLOCK),
        ("[project]\r\nx = 1", "\r\n" + BLOCK_CRLF),
        ("", "\n" + BLOCK),
    ],
    ids=["trailing-lf", "missing-final-newline-lf", "crlf-no-final-newline", "empty-document"],
)
def test_append_block_edits_without_removals_owns_eof_and_separator(text: str, expected: str) -> None:
    """Kills mutants M-EOF-OWN and M-EOF-INPLACE: append edits lose ownership or separator."""
    document = lex_toml(text)
    block = BLOCK_CRLF if "\r\n" in text else BLOCK
    edits = document.append_block_edits(block)
    assert edits == [TextEdit(TextSpan(len(text), len(text)), expected, EditOwnership.APPENDED_BLOCK)]


def test_append_block_edits_merges_contiguous_trailing_removed_lines_only() -> None:
    """Kills mutant M-EOF-OLD-PREFIX: trailing removed statements keep an extra blank line."""
    text = (
        '[project]\nurls.Homepage = "https://old.invalid"\n'
        "# separator comment\n"
        'urls.Issues = "https://old.invalid/issues"\n'
        'urls.Source = "https://old.invalid/source"'
    )
    document = lex_toml(text)
    statements = document.descendants(URLS)
    removed = [statement.line_span for statement in statements]
    edits = document.append_block_edits(BLOCK, removed=removed)
    assert len(edits) == 2
    assert edits[0] == TextEdit(removed[0], "")
    assert edits[0].ownership is EditOwnership.IN_PLACE
    assert edits[1] == TextEdit(TextSpan(removed[1].start, len(text)), BLOCK, EditOwnership.APPENDED_BLOCK)
    assert text[removed[1].start : removed[1].start + len("urls.Issues")] == "urls.Issues"


def test_append_block_edits_trailing_removed_at_document_start_adds_line_ending() -> None:
    """Kills mutant M-EOF-OLD-PREFIX: a trailing removal with prefix not ending in newline."""
    text = 'urls.Homepage = "https://old.invalid"\n'
    document = lex_toml(text)
    edits = document.append_block_edits(BLOCK, removed=[TextSpan(0, len(text))])
    assert edits == [TextEdit(TextSpan(0, len(text)), "\n" + BLOCK, EditOwnership.APPENDED_BLOCK)]


@pytest.mark.parametrize(
    ("spans", "message"),
    [
        (
            [TextSpan(-1, 1)],
            f"removed span (-1, 1) is out of bounds for text length {len(_TEST_DOCUMENT)}",
        ),
        (
            [TextSpan(5, 2)],
            f"removed span (5, 2) is out of bounds for text length {len(_TEST_DOCUMENT)}",
        ),
        (
            [TextSpan(2, 25)],
            f"removed span (2, 25) is out of bounds for text length {len(_TEST_DOCUMENT)}",
        ),
        (
            [TextSpan(0, 6), TextSpan(4, 8)],
            "removed span (4, 8) overlaps an earlier removed span ending at 6",
        ),
    ],
    ids=["negative", "inverted", "past-eof", "overlap"],
)
def test_append_block_edits_refuses_invalid_removed_spans_exact(spans: list[TextSpan], message: str) -> None:
    """Kills mutant: accepting out-of-bounds or overlapping removed line spans."""
    document = lex_toml(_TEST_DOCUMENT)
    with pytest.raises(ValueError) as raised:
        document.append_block_edits(BLOCK, removed=spans)
    assert str(raised.value) == message


def _appended_case(
    original: str, replacement: str, *, ownership: EditOwnership = EditOwnership.APPENDED_BLOCK
) -> tuple[list[TextEdit], str]:
    edits = [TextEdit(TextSpan(len(original), len(original)), replacement, ownership)]
    return edits, apply_edits(original, edits, "doc")


def _assert_refused(
    original: str, edits: list[TextEdit], message: str, *, rendered: str | None = None
) -> None:
    target = apply_edits(original, edits, "doc") if rendered is None else rendered
    with pytest.raises(ValueError) as raised:
        assert_preserved(original, target, (URLS,), "doc", edits=edits)
    assert str(raised.value) == message


def test_assert_preserved_grants_one_leading_terminator_for_an_appended_block() -> None:
    """Kills mutant M-EOF-OWN: a valid appended separator newline is refused as outside bytes."""
    original = '[project]\nname = "sample"\n[tool]\nkeep = 1'
    edits, rendered = _appended_case(original, "\n" + BLOCK)
    assert_preserved(original, rendered, (URLS,), "doc", edits=edits)
    crlf_original = '[project]\r\nname = "sample"\r\n[tool]\r\nkeep = 1'
    crlf_edits, crlf_rendered = _appended_case(crlf_original, "\r\n" + BLOCK_CRLF)
    assert_preserved(crlf_original, crlf_rendered, (URLS,), "doc", edits=crlf_edits)


@pytest.mark.parametrize(
    ("original", "replacement", "label"),
    [
        (
            '[project]\nname = "sample"\n[tool]\nkeep = 1',
            "\n\n" + BLOCK,
            "extra-blank-line",
        ),
        (
            '[project]\nname = "sample"\n[tool]\nkeep = 1\n',
            "\n" + BLOCK,
            "preceding-newline",
        ),
        (
            '[project]\r\nname = "sample"\r\n[tool]\r\nkeep = 1',
            "\n" + BLOCK,
            "lf-in-crlf",
        ),
    ],
)
def test_assert_preserved_refuses_extra_or_mismatched_separator_bytes_exact(
    original: str, replacement: str, label: str
) -> None:
    """Kills mutants M-EOF-BLANK and M-EOF-CRLF: only one matching terminator is granted."""
    del label
    edits, _rendered = _appended_case(original, replacement)
    _assert_refused(original, edits, "doc: bytes outside owned spans changed")


def test_assert_preserved_refuses_an_in_place_separator_newline() -> None:
    """Kills mutant M-EOF-INPLACE: IN_PLACE ownership grants no separator bytes."""
    original = '[project]\nname = "sample"\n[tool]\nkeep = 1'
    edits, _rendered = _appended_case(original, "\n" + BLOCK, ownership=EditOwnership.IN_PLACE)
    _assert_refused(original, edits, "doc: bytes outside owned spans changed")


def test_assert_preserved_accepts_an_appended_block_inside_an_owned_span() -> None:
    """Kills mutant: refusing an appended-block edit whose original span is owned, not EOF-empty."""
    original = '[project]\nurls = { Homepage = "https://old.invalid" }\n[tool]\nx = 1\n'
    document = lex_toml(original)
    statement = document.find(URLS)[0]
    edit = TextEdit(statement.line_span, BLOCK, EditOwnership.APPENDED_BLOCK)
    rendered = apply_edits(original, [edit], "doc")
    assert_preserved(original, rendered, (URLS,), "doc", edits=[edit])


def test_assert_preserved_refuses_a_non_boundary_appended_edit_span_exact() -> None:
    """Kills mutant M-EOF-SEAM-WRONG: granting seam ownership to an unowned interior span."""
    original = '[project]\nname = "sample"\n# note\n'
    start = original.index("# note")
    edit = TextEdit(TextSpan(start, len(original)), BLOCK, EditOwnership.APPENDED_BLOCK)
    _assert_refused(original, [edit], "doc: appended block edit span is not an owned EOF boundary")


def test_assert_preserved_refuses_rendered_text_that_does_not_match_the_edits() -> None:
    """Kills mutant: granting a seam span from edits that did not produce the rendered text."""
    original = '[project]\nname = "sample"\n[tool]\nkeep = 1'
    edit = TextEdit(TextSpan(len(original), len(original)), "\n" + BLOCK, EditOwnership.APPENDED_BLOCK)
    _assert_refused(
        original, [edit], "doc: rendered text does not match the supplied edits", rendered=original
    )
