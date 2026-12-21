"""Printable delimiter wrapper matrix for both text redaction doors (#2435, #2386)."""

from __future__ import annotations

import pytest

from safe_url.text_spans import DELIMITERS, QuoteMode, WrapperKind
from tests._redaction_helpers import (
    assert_both_doors,
    assert_fresh_masked_idempotent,
    assert_quiet_text_doors,
)

_ROSTER = tuple(DELIMITERS)
_EXPECTED_ROSTER = (
    (WrapperKind.DOUBLE_QUOTE, '"', '"', QuoteMode.BACKSLASH_DOUBLE),
    (WrapperKind.SINGLE_QUOTE, "'", "'", QuoteMode.BACKSLASH_DOUBLE),
    (WrapperKind.BACKTICK, "`", "`", QuoteMode.BACKSLASH),
    (WrapperKind.PAREN, "(", ")", QuoteMode.STACK),
    (WrapperKind.BRACKET, "[", "]", QuoteMode.STACK),
    (WrapperKind.BRACE, "{", "}", QuoteMode.STACK),
    (WrapperKind.ANGLE, "<", ">", QuoteMode.STACK),
    (WrapperKind.CURLY_DOUBLE, "\u201c", "\u201d", QuoteMode.STACK),
    (WrapperKind.CURLY_SINGLE, "\u2018", "\u2019", QuoteMode.STACK),
    (WrapperKind.GUILLEMET, "\u00ab", "\u00bb", QuoteMode.STACK),
    (WrapperKind.SINGLE_GUILLEMET, "\u2039", "\u203a", QuoteMode.STACK),
    (WrapperKind.CORNER, "\u300c", "\u300d", QuoteMode.STACK),
    (WrapperKind.WHITE_CORNER, "\u300e", "\u300f", QuoteMode.STACK),
    (WrapperKind.ANGLE_BRACKET, "\u3008", "\u3009", QuoteMode.STACK),
    (WrapperKind.DOUBLE_ANGLE_BRACKET, "\u300a", "\u300b", QuoteMode.STACK),
    (WrapperKind.LENTICULAR, "\u3010", "\u3011", QuoteMode.STACK),
    (WrapperKind.FULLWIDTH_PAREN, "\uff08", "\uff09", QuoteMode.STACK),
    (WrapperKind.FULLWIDTH_BRACKET, "\uff3b", "\uff3d", QuoteMode.STACK),
    (WrapperKind.FULLWIDTH_BRACE, "\uff5b", "\uff5d", QuoteMode.STACK),
)


def test_delimiter_roster_is_exact_nineteen_typed_rows() -> None:
    """Kills D1-D19: a roster opener, closer, kind, or quote mode altered or dropped."""
    assert len(DELIMITERS) == 19
    actual = tuple((row.kind, row.opener, row.closer, row.quote_mode) for row in DELIMITERS)
    assert actual == _EXPECTED_ROSTER
    assert len({row.kind for row in DELIMITERS}) == 19


def _indexed_rows() -> tuple[tuple[str, str, str], ...]:
    rows: list[tuple[str, str, str]] = []
    for index, row in enumerate(_ROSTER, start=1):
        opener, closer = row.opener, row.closer
        next_closer = _ROSTER[index % len(_ROSTER)].closer
        label = f"D{index}-{row.kind.value}"
        rows.append((f"N1-{label}", f"{opener}token={closer} VALUE", "[REDACTED]"))
        rows.append(
            (f"N2-{label}", f"see {opener}https://e.test/p?token=SECRET{closer} now", "see [REDACTED] now")
        )
        rows.append((f"N3-{label}", f"{opener}token{closer}: SECRET", "[REDACTED]"))
        rows.append((f"V1-{label}", f"token = {opener}VALUE ONE{closer}", "[REDACTED]"))
        rows.append((f"V2-{label}", f"token={opener}VALUE ONE{closer}", "[REDACTED]"))
        rows.append(
            (
                f"GAP-{label}",
                f"prefix token = {opener}VALUE ONE{closer} next",
                "prefix [REDACTED] next",
            )
        )
        rows.append(
            (
                f"ATTACHED-{label}",
                f"prefix token={opener}VALUE ONE{closer} next",
                "prefix [REDACTED] next",
            )
        )
        rows.append((f"V3-{label}", f"https://e.test/p?token={opener}VALUE ONE{closer}", "[REDACTED]"))
        rows.append((f"V4-{label}", f"{opener}https://e.test/p?token=SECRET{closer}", "[REDACTED]"))
        rows.append(
            (
                f"V5-q-{label}",
                f"{opener}https://e.test/p?q=hello{closer}",
                f"{opener}https://e.test/p?q=hello{closer}",
            )
        )
        rows.append(
            (
                f"V5-path-{label}",
                f"{opener}https://e.test/token{closer}",
                f"{opener}https://e.test/token{closer}",
            )
        )
        rows.append(
            (
                f"V5-path-eq-{label}",
                f"{opener}https://e.test/token{closer} = 5",
                f"{opener}https://e.test/token{closer} = 5",
            )
        )
        rows.append(
            (f"CLOSE-{label}", f"prefix token = {opener}VALUE{closer} next", "prefix [REDACTED] next")
        )
        rows.append((f"OPEN-{label}", f"token = {opener}VALUE ONE", "[REDACTED]"))
        rows.append((f"OPEN-RECORD-{label}", f"token = {opener}VALUE next\nkept", "[REDACTED]\nkept"))
        rows.append((f"MISMATCH-{label}", f"token = {opener}VALUE{next_closer} next", "[REDACTED]"))
        if row.quote_mode is QuoteMode.STACK:
            nest = f"token = {opener}{opener}VALUE ONE{closer}{closer} next"
        else:
            nest = f"token = {opener}VALUE \\{opener}ONE\\{opener} TWO{closer} next"
        rows.append((f"NEST-{label}", nest, "[REDACTED] next"))
    return tuple(rows)


_DELIMITER_ROWS = _indexed_rows()
_DELIMITER_IDS = [row[0] for row in _DELIMITER_ROWS]
_DELIMITER_CASES = [(row[1], row[2]) for row in _DELIMITER_ROWS]


@pytest.mark.parametrize(("text", "expected"), _DELIMITER_CASES, ids=_DELIMITER_IDS)
def test_delimiter_name_url_value_wrapper_and_failclosed_matrix(text: str, expected: str) -> None:
    """Kills D1-D19 open/close, C5-endswith, C6-mismatch, C7-failclosed, C8-attached, C9-nested, C10-gap."""
    assert_both_doors(text, expected)


_ESCAPE_ROWS = (
    ('prefix token = "VALUE\\" ONE" next', "prefix [REDACTED] next"),
    ("prefix token = 'VALUE\\' ONE' next", "prefix [REDACTED] next"),
    ("prefix token = `VALUE\\` ONE` next", "prefix [REDACTED] next"),
    ('token = "VALUE""ONE" next', "[REDACTED] next"),
    ("token = 'VALUE''ONE' next", "[REDACTED] next"),
    ('token = "VALUE ""ONE"" TWO" next', "[REDACTED] next"),
    ('token = "VALUE\\ ONE" next', "[REDACTED] next"),
    ('prefix token = "VALUE ONE" next', "prefix [REDACTED] next"),
    ('prefix token="VALUE ONE", next', "prefix [REDACTED]"),
    ("token = (VALUE [ONE) TWO]", "[REDACTED]"),
    ('("token=") VALUE', "[REDACTED]"),
    ('(("token=")) VALUE', "[REDACTED]"),
)
_ESCAPE_IDS = (
    "C1-double-escape",
    "C2-single-escape",
    "C3-backtick-escape",
    "C4-doubling-double",
    "C4-doubling-single",
    "C4-doubling-nested",
    "C10-escaped-space",
    "C10-gap-inside-wrapper",
    "C5-endswith-trailing-comma",
    "C6-mismatch-brackets",
    "C8-attached-nested-name",
    "C8-double-nested-name",
)


@pytest.mark.parametrize(("text", "expected"), _ESCAPE_ROWS, ids=_ESCAPE_IDS)
def test_escape_doubling_nested_and_mismatch_rows(text: str, expected: str) -> None:
    """Kills C1-double-escape, C2-single-escape, C3-backtick-escape, C4-doubling, C6-mismatch, C8-attached."""
    assert_both_doors(text, expected)


def test_masked_rows_are_idempotent_only_after_a_fresh_nonidentity_mask() -> None:
    """Kills ID1-identity-door and ID2-remask-marker on fresh pre-state masked rows."""
    secret_rows = [text for text, expected in _DELIMITER_CASES if expected != text]
    secret_rows.extend(text for text, expected in _ESCAPE_ROWS if expected != text)
    assert_fresh_masked_idempotent(secret_rows)


def test_quiet_wrapped_delimiter_rows_are_byte_identical_both_doors() -> None:
    """Kills ID1-identity-door on quiet rows and C9-URL-strip over-masking wrapped URLs."""
    quiet_rows = [text for text, expected in _DELIMITER_CASES if expected == text]
    assert len(quiet_rows) == 3 * len(_ROSTER)
    assert_quiet_text_doors(quiet_rows)


# ---------------------------------------------------------------- text_keys gap absorption

_KEYS_GAP_ROWS = (
    ('{"token\u00a0x":"SECRET"}', "[REDACTED]"),
    ('{"token\u2003x":"SECRET"}', "[REDACTED]"),
    ('{"token\u3000x":"SECRET"}', "[REDACTED]"),
    ('{"a b c":"SECRET"}', '{"a b c":"SECRET"}'),
    ('{"api\nkey":"SECRET"}', '{"api\n[REDACTED]'),
    ('{"api\rkey":"SECRET"}', '{"api\r[REDACTED]'),
    ('prefix {"token\u00a0x":"SECRET"} next', "prefix [REDACTED]"),
    ('prefix {"a b c":"SECRET"} next', 'prefix {"a b c":"SECRET"} next'),
    ('"token\u00a0x": "SECRET"', "[REDACTED]"),
    ('prefix token = "token\u00a0x":"SECRET" next', "prefix [REDACTED]"),
)
_KEYS_GAP_IDS = (
    "K1-nbsp-gap-inside-quote",
    "K2-emspace-gap-inside-quote",
    "K3-ideographic-gap-inside-quote",
    "K4-ascii-gap-inside-quote",
    "K5-record-break-inside-quote",
    "K5b-carriage-return-inside-quote",
    "K6-nbsp-gap-attached",
    "K7-ascii-gap-attached",
    "K8-nbsp-gap-colon-value",
    "K9-nbsp-gap-equals-value",
)


@pytest.mark.parametrize(("text", "expected"), _KEYS_GAP_ROWS, ids=_KEYS_GAP_IDS)
def test_text_keys_gap_absorption_rows(text: str, expected: str) -> None:
    """Kills text_keys gap-absorption mutants: NBSP/EM/IDEO gaps inside quotes,
    record-break inside quotes (not absorbed), multiple gaps inside quotes."""
    assert_both_doors(text, expected)


# ---------------------------------------------------------------- text_keys quote-close

_KEYS_AMBIG_ROWS = (
    ('"token":"SECRET"', "[REDACTED]"),
    ('prefix "token":"SECRET" next', "prefix [REDACTED]"),
    ('{"token":"SECRET", "page": 2}', "[REDACTED]"),
    ('prefix {"token":"SECRET", "page": 2} next', "prefix [REDACTED] next"),
    # Quote closes at end of segment (no remaining text)
    ('"key":"val"', "[REDACTED]"),
    ('prefix "key":"val" next', "prefix [REDACTED]"),
    # Mismatched delimiter: ambiguous state path
    ('prefix "unmatched secret next', "prefix \"unmatched secret next"),
    ('(unmatched"', "(unmatched\""),
)
_KEYS_AMBIG_IDS = (
    "K10-quote-closed-by-separator",
    "K11-quote-closed-by-separator-attached",
    "K12-json-with-gap-inside-quote",
    "K13-json-with-gap-inside-quote-attached",
    "K15-quote-closes-at-end",
    "K15b-quote-closes-at-end-attached",
    "K16-ambiguous-state",
    "K16b-ambiguous-state-attached",
)


@pytest.mark.parametrize(("text", "expected"), _KEYS_AMBIG_ROWS, ids=_KEYS_AMBIG_IDS)
def test_text_keys_quote_close_rows(text: str, expected: str) -> None:
    """Kills text_keys quote-close mutants: segment closes quote, left separate."""
    assert_both_doors(text, expected)
