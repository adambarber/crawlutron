"""Fail-closed wrapper completeness and trailing-separator parity matrix (#2455)."""

from __future__ import annotations

import pytest

from safe_url.secret_name_opinion import NameSink
from safe_url.text_delimiters import (
    _SENTENCE_MARKS,
    _SEPARATOR_CHARS,
    DELIMITERS,
    _flatten_delimiters,
    _ScanCompleteness,
)
from safe_url.text_spans import _strip_sentence_punctuation
from safe_url.url_redaction import (
    credential_finding,
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
)

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_RUNS = ("=", ":", "==", "::", "=:", ":=")
_CANARY = "SECRETVAL"


def _text_doors(value: str, *, keep_fragment: bool = True) -> tuple[str, str]:
    return (
        redact_urls_in_text(value, keep_fragment=keep_fragment, escape_controls=False),
        mask_urls_for_display(value, keep_fragment=keep_fragment),
    )


def _assert_both(value: str, expected: str) -> None:
    for door in _text_doors(value, keep_fragment=False):
        assert door == expected, value


def test_every_mismatched_delimiter_pair_and_separator_run_masks_whole_component() -> None:
    """Kills M-FC-unclosed-branch/M-FC-partial-runs across the full mismatched roster."""
    for row in DELIMITERS:
        for other in DELIMITERS:
            if other.kind is row.kind:
                continue
            for run in _RUNS:
                url = f"https://e.test/p?q={row.opener}token{run}{_CANARY}{other.closer}"
                expected = "https://e.test/p?[REDACTED]"
                for sink in _SINKS:
                    assert redact_url(url, keep_fragment=True, sink=sink) == expected, (url, sink)
                assert _text_doors(url) == ("[REDACTED]", "[REDACTED]"), url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://e.test/p?q=(token:SECRETVAL]",
            "https://e.test/p?[REDACTED]",
        ),
        (
            "https://e.test/p?q=(token:SECRETVAL",
            "https://e.test/p?[REDACTED]",
        ),
        (
            "https://e.test/p?q=[token:SECRETVAL)",
            "https://e.test/p?[REDACTED]",
        ),
        (
            "https://e.test/p?q={token:SECRETVAL)",
            "https://e.test/p?[REDACTED]",
        ),
        (
            "https://e.test/p?q=<token:SECRETVAL)",
            "https://e.test/p?[REDACTED]",
        ),
        (
            'https://e.test/p?q="(token:SECRETVAL)"',
            "https://e.test/p?[REDACTED]",
        ),
        (
            "https://e.test/p?q=%28token%3ASECRETVAL",
            "https://e.test/p?[REDACTED]",
        ),
        (
            "https://e.test/p?q=%28token%3ASECRETVAL%5D",
            "https://e.test/p?[REDACTED]",
        ),
        (
            "https://e.test/(token:SECRETVAL",
            "https://e.test/[REDACTED]",
        ),
        (
            "https://e.test/[token:SECRETVAL)",
            "https://e.test/[REDACTED]",
        ),
        (
            "https://e.test/%28token%3ASECRETVAL",
            "https://e.test/[REDACTED]",
        ),
        (
            "https://e.test/p#(token:SECRETVAL",
            "https://e.test/p#[REDACTED]",
        ),
        (
            "https://e.test/p#[token:SECRETVAL)",
            "https://e.test/p#[REDACTED]",
        ),
        (
            "https://e.test/p#%28token%3ASECRETVAL",
            "https://e.test/p#[REDACTED]",
        ),
        (
            "https://token(/x",
            "https://[REDACTED]/x",
        ),
        (
            "https://host<token/x",
            "https://[REDACTED]/x",
        ),
        (
            "https://token[host/x",
            "https://[REDACTED]/x",
        ),
        (
            "https://host%28token/x",
            "https://[REDACTED]/x",
        ),
        (
            "https://host%40evil.example/x",
            "https://[REDACTED]/x",
        ),
    ],
)
def test_unmatched_mismatched_quote_stack_and_encoded_components_mask_whole(url: str, expected: str) -> None:
    """Kills M-FC-complete-flag/M-FC-unclosed-branch on every URL component and encoding."""
    for sink in _SINKS:
        assert redact_url(url, keep_fragment=True, sink=sink) == expected, (url, sink)
    for door in _text_doors(url):
        assert door == "[REDACTED]", url
    assert _CANARY not in redact_url(url, keep_fragment=True)


@pytest.mark.parametrize(
    "text",
    [
        "(token:SECRETVAL]",
        "(token:SECRETVAL",
        "[token:SECRETVAL)",
        "{token:SECRETVAL)",
        "<token:SECRETVAL)",
        '"(token:SECRETVAL)"',
        "token:SECRETVAL)",
        "%28token%3ASECRETVAL",
        "%28token%3ASECRETVAL%5D",
        "prefix (token:SECRETVAL next",
        "prefix (token:SECRETVAL] next",
    ],
)
def test_text_token_unmatched_mismatched_quote_stack_and_encoded_mask_whole(text: str) -> None:
    """Kills M-FC-complete-flag on plain text tokens through both text doors."""
    for door in _text_doors(text):
        assert door == ("prefix [REDACTED]" if text.startswith("prefix ") else "[REDACTED]"), text
        assert _CANARY not in door


@pytest.mark.parametrize(
    "text",
    [
        "hello)",
        "?q=hello)",
        "?q=()",
        "?q=hello&()",
        "?q=hello:",
        "https://e.test/p?q=hello:",
        "page: ()",
        "note: hello",
        "ValueError:",
        "prefix matched: ()",
    ],
)
def test_quiet_lone_closing_matched_and_colon_rows_stay_byte_identical(text: str) -> None:
    """Kills M-FC-complete-flag/M-P2-open-pair-strip on quiet text rows."""
    for door in _text_doors(text):
        assert door == text, text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\"'`(token:SECRET)`'\"", "[REDACTED]"),
        ('token = "a\\=b" next', "[REDACTED] next"),
        ('x = "a"([)\' next', "x = [REDACTED]"),
        ("token: (VALUE\nrest", "[REDACTED]\nrest"),
        ('token = ("VALUE \u00a0 ONE next', "[REDACTED]"),
        ('token = "VALUE ONE" tail', "[REDACTED] tail"),
        ("token = (VALUE)tail next", "[REDACTED]"),
        ("prefix token = (VALUE ONE)tail next", "prefix [REDACTED]"),
        ('"token x":"SECRET"', "[REDACTED]"),
        ('prefix "token x":"SECRET" next', "prefix [REDACTED]"),
    ],
)
def test_nested_pending_escaped_and_ambiguous_wrapper_rows(text: str, expected: str) -> None:
    """Covers ambiguous/unclosed/pending-quote and deep iterative flatten branches."""
    _assert_both(text, expected)


@pytest.mark.parametrize("row", DELIMITERS)
def test_every_lone_asymmetric_closer_is_inert_and_every_matched_quiet_wrapper_holds(row) -> None:
    """Kills M-FC-unclosed-branch over-masking lone closers and matched quiet wrappers."""
    if row.closer != row.opener:
        lone = f"hello{row.closer}"
        for door in _text_doors(lone):
            assert door == lone, lone
    wrapped = f"{row.opener}https://e.test/p?q=hello{row.closer}"
    for door in _text_doors(wrapped):
        assert door == wrapped, wrapped


@pytest.mark.parametrize(
    ("url", "url_expected", "text_expected"),
    [
        ("https://e.test/p?q=token:", "https://e.test/p?[REDACTED]", "[REDACTED]"),
        ("https://e.test/p?q=token:;", "https://e.test/p?[REDACTED]", "[REDACTED]"),
        ("https://e.test/p?q=token:.", "https://e.test/p?[REDACTED]", "[REDACTED]"),
        ("https://e.test/p?q=token:)", "https://e.test/p?[REDACTED]", "[REDACTED]"),
        ("https://e.test/p?q=token: VALUE", "<unparseable-url>", "[REDACTED]"),
    ],
)
def test_trailing_separator_rows_mask_url_and_consume_text_value_span(
    url: str, url_expected: str, text_expected: str
) -> None:
    """Kills M-P2-sentence-colon/M-P2-semicolon/M-P2-open-pair-strip exact rows."""
    for sink in _SINKS:
        assert redact_url(url, keep_fragment=True, sink=sink) == url_expected, (url, sink)
    for door in _text_doors(url):
        assert door == text_expected, url
    assert credential_finding(url) is not None, url


def test_reverse_quiet_trailing_colon_is_byte_identical_both_doors_and_sinks() -> None:
    """Reverse quiet row: a non-secret trailing colon keeps every byte."""
    url = "https://e.test/p?q=hello:"
    for sink in _SINKS:
        assert redact_url(url, keep_fragment=True, sink=sink) == url, sink
    assert credential_finding(url) is None
    for door in _text_doors(url):
        assert door == url, url


def test_sentence_marks_are_disjoint_from_separators_and_never_strip_them() -> None:
    """Kills M-P2-sentence-colon/M-P2-semicolon by exact roster and strip contract."""
    assert _SENTENCE_MARKS == frozenset(".,!?")
    assert _SENTENCE_MARKS.isdisjoint(_SEPARATOR_CHARS)
    assert not (_SENTENCE_MARKS & frozenset(":;=&"))
    assert _strip_sentence_punctuation("token:;=&") == "token:;=&"
    assert _strip_sentence_punctuation("token).!?") == "token"


_QUIETNESS_MATRIX = (
    "https://e.test/p?q=hello",
    "https://e.test/p?q=hello:",
    "https://e.test/p?q=hello)",
    "https://@host/x",
    "https://token.example:8080/p",
    "https://e.test/p?q=hello%26world",
    "https://e.test/p?q=()",
    "https://e.test/p?q=token:SECRET",
    "https://e.test/p?q=(token:SECRET",
    "https://e.test/p?q=token:",
    "https://e.test/p?q=token:;",
    "https://e.test/p?q=token:.",
    "https://e.test/p?q=token:)",
    "https://e.test/p?q=token%3ASECRET",
    "https://e.test/p?q=%28token%3ASECRET",
    "https://e.test/token(/x",
    "https://e.test/p#token:SECRET",
    "https://e.test/p;token=SECRET",
    "https://host;q=token%3ASECRET/x.",
    "https://host;q=token%3ASECRET/x)",
)


def test_url_and_text_quietness_are_bidirectional_for_same_flags() -> None:
    """Kills M-P2-direction: URL masked masks every text door; quiet keeps exact bytes."""
    for url in _QUIETNESS_MATRIX:
        for sink in _SINKS:
            projected = redact_url(url, keep_fragment=True, sink=sink)
            finding = credential_finding(url, sink=sink)
            for door in _text_doors(url):
                if projected == url:
                    assert finding is None, (url, sink)
                    assert door == url, (url, sink)
                else:
                    assert door == "[REDACTED]", (url, sink, door)


def test_flatten_delimiters_reports_typed_unclosed_and_never_partial_runs() -> None:
    """Kills M-FC-unclosed-branch and M-FC-partial-runs on the shared boundary result."""
    for text in ("(token:SECRET", "(token:SECRET]", "[token:SECRET)"):
        result = _flatten_delimiters(text)
        assert result.complete is False, text
        assert result.completeness is not _ScanCompleteness.COMPLETE, text
        assert result.text == "", text
    complete = _flatten_delimiters("(token:SECRET)")
    assert complete.complete is True
    assert complete.completeness is _ScanCompleteness.COMPLETE
    assert complete.text == "token:SECRET"


def test_sentence_punctuation_strip_never_removes_semicolon_separator() -> None:
    """Kills M-P2-sentence-colon/M-P2-semicolon on separator tail characters."""
    assert _strip_sentence_punctuation("a;") == "a;"
    assert _strip_sentence_punctuation("a:") == "a:"
    assert _strip_sentence_punctuation("a)") == "a"
