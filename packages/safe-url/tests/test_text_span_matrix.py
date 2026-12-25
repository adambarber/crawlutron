"""Typed segment and value-span hostile matrix for the text redaction doors (#2386, #2435)."""

from __future__ import annotations

import pytest

from safe_url.url_redaction import mask_urls_for_display, redact_urls_in_text

_INVISIBLE_TOKENS = (
    "\u00a0",
    "\u2003",
    "\u3000",
    "\u2028",
    "\u0085",
    "\u1680",
    "\u2029",
    "\u202f",
    "\u205f",
    "\u200b",
    "\ufeff",
    "\u200d",
    "\u0301",
    "\u034f",
    "\x00",
    "\x7f",
)

_A_ROWS = (
    ("prefix token = \u00a0 \u00a0 SECRET", "prefix [REDACTED]"),
    ("prefix token = \u00a0\u00a0 SECRET", "prefix [REDACTED]"),
    ("prefix token = \u00a0", "prefix [REDACTED] \u00a0"),
    ("prefix token= \u00a0", "prefix [REDACTED] \u00a0"),
    ("prefix token= \u00a0 ", "prefix [REDACTED] \u00a0 "),
    ("prefix token= ", "prefix [REDACTED] "),
    ("token\n= VALUE", "token\n= VALUE"),
    ("token\n= SECRET", "token\n= SECRET"),
    ("token =\nSECRET", "[REDACTED]\nSECRET"),
    ("token=\nSECRET", "[REDACTED]\nSECRET"),
    ("token= \nSECRET", "[REDACTED] \nSECRET"),
    ("prefix page = \u00a0 hello", "prefix page = \u00a0 hello"),
    ("prefix page = \u00a0 2", "prefix page = \u00a0 2"),
    ("hi \u00a0 there", "hi \u00a0 there"),
    ("prefix \u00a0token= SECRET", "prefix [REDACTED]"),
    ("visit https://e.test/p?q=hello now", "visit https://e.test/p?q=hello now"),
)

_B_ROWS = (
    ("token = = VALUE", "[REDACTED]"),
    ("token = =", "[REDACTED]"),
    ("token == VALUE", "[REDACTED]"),
    ("token === VALUE", "[REDACTED]"),
    ("token ===", "[REDACTED]"),
    ("token = == SECRET", "[REDACTED]"),
    ("token = = = VALUE", "[REDACTED]"),
    ("token = token = SECRET", "[REDACTED]"),
    ("token=token=SECRET", "[REDACTED]"),
    ("token= SECRET=OTHER", "[REDACTED]"),
    ("token= SECRET=OTHER next", "[REDACTED] next"),
    ("token = VALUE =SECRET next", "[REDACTED] next"),
    ("token = VALUE = SECRET next", "[REDACTED] next"),
    ("token \u00a0= SECRET", "[REDACTED]"),
    ("token \u00a0=SECRET", "[REDACTED]"),
    ("token\u00a0= SECRET", "[REDACTED]"),
    ("token\u00a0 =SECRET", "[REDACTED]"),
    ("token \u00a0 = SECRET", "[REDACTED]"),
    ("token\u00a0=\u00a0SECRET", "[REDACTED]"),
    ("token=SECRET next", "[REDACTED]"),
    ("token=SECRET next ", "[REDACTED] "),
    ("token=SECRET/ next", "[REDACTED] next"),
    ("token=SECRET< next", "[REDACTED]"),
    ("token=SECRET> next", "[REDACTED] next"),
    ("/token=SECRET next", "[REDACTED] next"),
    ("token=SECRET\nnext", "[REDACTED]\nnext"),
    ("a\ntoken=SECRET next\nb", "a\n[REDACTED]\nb"),
    ("token = token= SECRET", "[REDACTED]"),
    ("token = \u00a0hello", "[REDACTED]"),
    ("prefix token hello", "prefix token hello"),
    ("ValueError:token= SECRET", "[REDACTED]"),
    ("ValueError:Authorization:Bearer SECRET", "[REDACTED]"),
    ("ValueError:Authorization: Bearer SECRET", "[REDACTED]"),
    ("https%3A%2F%2Fe.test%2Fp%3Ftoken%3DSECRET", "[REDACTED]"),
    ("https%3A%2F%2Fe.test%2Fp=q", "[REDACTED]"),
)

_C_ROWS = (
    ("https://e.test/token = 5", "https://e.test/token = 5"),
    ("(https://e.test/token) = 5", "(https://e.test/token) = 5"),
    ('"https://e.test/token" = 5', '"https://e.test/token" = 5'),
    ("https://e.test/token =SECRET", "https://e.test/token =SECRET"),
    ("(//)", "[REDACTED]"),
    ("https://e.test/p?token = 5", "[REDACTED]"),
    ("(https://e.test/p?token) = 5", "[REDACTED]"),
    ('"https://e.test/p?token" = 5', "[REDACTED]"),
    ("https://e.test/p?token= \u00a0 SECRET", "[REDACTED]"),
    ("https://e.test/p?token= \u00a0 SECRET next", "[REDACTED] next"),
    ("https://e.test/p?token= VALUE", "[REDACTED]"),
    ('https://e.test/p?token= "VALUE ONE" next', "[REDACTED] next"),
    ('https://e.test/p?token= "VALUE ONE next', "[REDACTED]"),
    ("https://e.test/p?token= (VALUE ONE) next", "[REDACTED] next"),
    ('https://e.test/p?token="VALUE ONE" next', "[REDACTED] next"),
    ('https://e.test/p?token="VALUE ONE", next', "[REDACTED] next"),
    ("https://e.test/p?token= = SECRET", "[REDACTED]"),
    ("https://e.test/p?token= VALUE =SECRET next", "[REDACTED] next"),
    ("https://e.test/p?token= https://e.test/x?token=SECRET next", "[REDACTED] next"),
    ("(https://e.test/p?token&#x65;n=SECRET)", "[REDACTED]"),
    ("prefix page= 2", "prefix page= 2"),
    ("prefix page= \u00a0 2", "prefix page= \u00a0 2"),
    ("prefix page= https://e.test/x?token=SECRET next", "prefix page= [REDACTED] next"),
    ("prefix page= \u00a0", "prefix page= \u00a0"),
)

_D_ROWS = (
    ('prefix token = "VALUE ONE" next', "prefix [REDACTED] next"),
    ('prefix token = "VALUE ONE", next', "prefix [REDACTED]"),
    ("prefix token = (VALUE ONE) next", "prefix [REDACTED] next"),
    ("prefix token = [VALUE ONE] next", "prefix [REDACTED] next"),
    ("prefix token = {VALUE ONE} next", "prefix [REDACTED] next"),
    ('prefix token = "VALUE \u00a0 ONE" next', "prefix [REDACTED] next"),
    ('prefix token = ("VALUE ONE" ) next', "prefix [REDACTED] next"),
    ('prefix token = "VALUE ONE next', "prefix [REDACTED]"),
    ('prefix token = "VALUE ONE\nnext line', "prefix [REDACTED]\nnext line"),
    ('prefix token = "VALUE ONE\nnext" tail', "prefix [REDACTED]\n[REDACTED]"),
    ('prefix token="VALUE ONE\nnext" tail', "prefix [REDACTED]\n[REDACTED]"),
    ('prefix token="VALUE ONE" next', "prefix [REDACTED] next"),
    ('prefix token="VALUE ONE", next', "prefix [REDACTED] next"),
    ("prefix token=(VALUE ONE) next", "prefix [REDACTED] next"),
    ('prefix token="VALUE ONE\nnext line', "prefix [REDACTED]\nnext line"),
    ('prefix token="VALUE ONE', "prefix [REDACTED]"),
    ('token = "VALUE ONE" next', "[REDACTED] next"),
    ('token = "VALUE ONE\nnext', "[REDACTED]\nnext"),
    ('token = "VALUE ONE next', "[REDACTED]"),
    ('token="VALUE ONE" next', "[REDACTED]"),
    ('token="VALUE ONE', "[REDACTED]"),
    ('prefix https://e.test/p?token = "VALUE ONE" next', "prefix [REDACTED] next"),
    ("prefix https://e.test/p?token = (VALUE ONE) next", "prefix [REDACTED] next"),
    ('prefix https://e.test/p?token="VALUE ONE" next', "prefix [REDACTED] next"),
    ('prefix https://e.test/p?token="VALUE ONE\nnext line', "prefix [REDACTED]\nnext line"),
    ('https://e.test/p?token= "VALUE ONE" next', "[REDACTED] next"),
    ('https://e.test/token = "VALUE ONE" next', 'https://e.test/token = "VALUE ONE" next'),
    ("user:secret @host", "[REDACTED]@host"),
    ("https://user:hunter2 word@host/x", "https://[REDACTED]@host/x"),
)

_ALL_ROWS = (*_A_ROWS, *_B_ROWS, *_C_ROWS, *_D_ROWS)


def _assert_both(text: str, expected: str) -> None:
    assert redact_urls_in_text(text, escape_controls=False) == expected, text
    assert mask_urls_for_display(text) == expected, text


@pytest.mark.parametrize("token", _INVISIBLE_TOKENS)
def test_every_invisible_whitespace_control_mark_token_is_skipped_before_a_value(token: str) -> None:
    """Kills N2 non-ASCII whitespace token and N4 whitespace-token skip mutants for both doors."""
    _assert_both(f"prefix token = {token} SECRET", "prefix [REDACTED]")
    _assert_both(f"prefix token= {token} SECRET", "prefix [REDACTED]")
    _assert_both(f"prefix token = {token} SECRET next", "prefix [REDACTED] next")
    _assert_both(f"prefix page = {token} hello", f"prefix page = {token} hello")


@pytest.mark.parametrize(("text", "expected"), _A_ROWS)
def test_invisible_token_trailing_gap_and_record_break_matrix(text: str, expected: str) -> None:
    """Kills N6 trailing gap, N7 record break, and N4 whitespace skip mutants."""
    _assert_both(text, expected)


@pytest.mark.parametrize(("text", "expected"), _B_ROWS)
def test_operator_chain_mixed_gap_and_record_start_matrix(text: str, expected: str) -> None:
    """Kills N3 operator acceptance, N5 mixed gap, N10 swap, N11 chain, N24 record-start /<>."""
    _assert_both(text, expected)


@pytest.mark.parametrize(("text", "expected"), _C_ROWS)
def test_url_open_pair_quiet_exclusion_and_chain_matrix(text: str, expected: str) -> None:
    """Kills N12 quiet-URL exclusion direction mutants, N13 open-pair-in-value, N11 chain."""
    _assert_both(text, expected)


@pytest.mark.parametrize(("text", "expected"), _D_ROWS)
def test_quoted_bracket_wrapper_span_and_userinfo_matrix(text: str, expected: str) -> None:
    """Kills N14-N23 wrapper stack, tail, record break, attached and whole-token balance mutants."""
    _assert_both(text, expected)


def test_new_text_span_rows_are_idempotent_for_both_doors() -> None:
    """Kills mutant: a second pass degrading a marker or re-masking a masked span."""
    for text, _expected in _ALL_ROWS:
        for door in (lambda value: redact_urls_in_text(value, escape_controls=False), mask_urls_for_display):
            once = door(text)
            assert door(once) == once, (text, once)


_COLON_OPEN_TAIL_ROWS = (
    ("token:", "[REDACTED]"),
    ("token:\nSECRET", "[REDACTED]\nSECRET"),
    ("token: \u00a0 SECRET", "[REDACTED]"),
    ("token: = SECRET", "[REDACTED]"),
    ("token: ([)SECRET", "[REDACTED]"),
    ("token = (VALUE]", "[REDACTED]"),
    ("token = VALUE\n= SECRET", "[REDACTED]\n= SECRET"),
    ("token:SECRET\nnext", "[REDACTED]\nnext"),
)


@pytest.mark.parametrize(("text", "expected"), _COLON_OPEN_TAIL_ROWS)
def test_colon_open_tail_break_and_unbalanced_wrapper_rows(text: str, expected: str) -> None:
    """Kills mutants: colon open tail skipping record-break/gap/operator and unbalanced wrappers."""
    _assert_both(text, expected)
