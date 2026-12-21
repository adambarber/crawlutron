"""Exact refusal rows for malformed unified-diff input shapes."""

from __future__ import annotations

import pytest

from scripts.coverage_own_diff import changed_lines
from scripts.git_diff import DiffParseError

_MALFORMED = (
    (
        "truncated-old",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n+added\n",
        "truncated hunk: 1 old and 0 new line(s) missing",
    ),
    (
        "truncated-new",
        "--- a/x.py\n+++ b/x.py\n@@ -1,0 +1,2 @@\n+only\n",
        "truncated hunk: 0 old and 1 new line(s) missing",
    ),
    (
        "overrun-partial",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n+both\n+extra\n",
        "hunk line exceeds declared counts: '+extra'",
    ),
    (
        "overrun-zero",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n+extra\n",
        "hunk line exceeds declared counts: '+extra'",
    ),
    (
        "context-overrun",
        "--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,2 @@\n+new\n context\n",
        "hunk line exceeds declared counts: ' context'",
    ),
    (
        "deleted-overrun",
        "--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,2 @@\n+first\n-old\n",
        "hunk line exceeds declared counts: '-old'",
    ),
    (
        "backslash-after-zero",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n\\ bogus\n",
        "unrecognized diff line inside hunk: '\\\\ bogus'",
    ),
    (
        "malformed-hunk-close",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1\n",
        "malformed hunk header: '@@ -1 +1'",
    ),
    (
        "malformed-hunk-number",
        "--- a/x.py\n+++ b/x.py\n@@ -x +1 @@\n",
        "malformed hunk header: '@@ -x +1 @@'",
    ),
    (
        "malformed-hunk-prefix",
        "--- a/x.py\n+++ b/x.py\n@@bad\n",
        "malformed hunk header: '@@bad'",
    ),
    (
        "malformed-hunk-separator",
        "--- a/x.py\n+++ b/x.py\n@@ -1+1 @@\n",
        "malformed hunk header: '@@ -1+1 @@'",
    ),
    (
        "hunk-without-file-header",
        "@@ -1 +1 @@\n",
        "hunk header without file header: '@@ -1 +1 @@'",
    ),
    (
        "unrecognized-inside",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n?bad\n",
        "unrecognized diff line inside hunk: '?bad'",
    ),
    (
        "malformed-quote-open",
        '--- a/x.py\n+++ "b/unterminated\n',
        "malformed quoted diff path: '\"b/unterminated'",
    ),
    (
        "malformed-quote-escape",
        '--- a/x.py\n+++ "b/bad\\q.py"\n',
        "malformed quoted diff path: '\"b/bad\\\\q.py\"'",
    ),
    (
        "malformed-quote-utf8",
        '--- a/x.py\n+++ "b/\\377.py"\n',
        "malformed quoted diff path: invalid UTF-8 in '\"b/\\\\377.py\"'",
    ),
    (
        "malformed-path-prefix",
        "--- a/x.py\n+++ wrong.py\n",
        "malformed diff path: 'wrong.py'",
    ),
    (
        "malformed-quote-trailing",
        '--- a/x.py\n+++ "b/x.py" extra\n',
        "malformed quoted diff path: '\"b/x.py\" extra'",
    ),
)


def _assert_refusal(text: str, message: str) -> None:
    with pytest.raises(DiffParseError) as raised:
        changed_lines(text)
    assert type(raised.value) is DiffParseError
    assert str(raised.value) == message


@pytest.mark.parametrize(("name", "text", "message"), _MALFORMED, ids=[item[0] for item in _MALFORMED])
def test_truncated_overrun_and_malformed_inputs_raise_exact(name: str, text: str, message: str) -> None:
    """Kills mutant M-DIFF-COUNTS and malformed-shape rows with exact DiffParseError text."""
    del name
    _assert_refusal(text, message)


_SHAPE_MALFORMED = (
    (
        "empty-old-prefix",
        "--- a/\n+++ b/x.py\n",
        "malformed diff path: 'a/'",
        "M-DIFF-EMPTY-PATH",
    ),
    (
        "empty-new-prefix",
        "--- a/x.py\n+++ b/\n",
        "malformed diff path: 'b/'",
        "M-DIFF-EMPTY-PATH",
    ),
    (
        "empty-old-raw",
        "--- \n+++ b/x.py\n",
        "malformed diff path: ''",
        "M-DIFF-EMPTY-PATH",
    ),
    (
        "empty-new-raw",
        "--- a/x.py\n+++ \n",
        "malformed diff path: ''",
        "M-DIFF-EMPTY-PATH",
    ),
    (
        "no-newline-junk-after-counts",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n\\ No newline at end of file junk\n",
        "unrecognized diff line inside hunk: '\\\\ No newline at end of file junk'",
        "M-DIFF-NO-NEWLINE-ZERO",
    ),
    (
        "no-newline-junk-mid-hunk",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n-old\n\\ No newline at end of file junk\n+new\n",
        "unrecognized diff line inside hunk: '\\\\ No newline at end of file junk'",
        "M-DIFF-NO-NEWLINE-MID",
    ),
    (
        "zero-zero-hunk",
        "--- a/x.py\n+++ b/x.py\n@@ -1,0 +1,0 @@\n",
        "malformed hunk header: '@@ -1,0 +1,0 @@'",
        "M-DIFF-ZERO-HUNK",
    ),
    (
        "quoted-old-tab",
        '--- "a/x.py"\t\n+++ b/x.py\n',
        "malformed quoted diff path: '\"a/x.py\"\\t'",
        "M-DIFF-QUOTED-TAB",
    ),
    (
        "quoted-new-tab",
        '--- a/x.py\n+++ "b/x.py"\t\n',
        "malformed quoted diff path: '\"b/x.py\"\\t'",
        "M-DIFF-QUOTED-TAB",
    ),
    (
        "hunk-header-junk",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@junk\n",
        "malformed hunk header: '@@ -1 +1 @@junk'",
        "M-DIFF-HUNK-REMAINDER",
    ),
    (
        "hunk-header-tab-suffix",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\tjunk\n",
        "malformed hunk header: '@@ -1 +1 @@\\tjunk'",
        "M-DIFF-HUNK-REMAINDER",
    ),
    (
        "no-newline-leading",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n\\ No newline at end of file\n-old\n+new\n",
        "misplaced no-newline marker: '\\\\ No newline at end of file'",
        "M-DIFF-MARKER-LEADING",
    ),
    (
        "no-newline-repeated-mid",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n\\ No newline at end of file\n"
        "\\ No newline at end of file\n+new\n",
        "misplaced no-newline marker: '\\\\ No newline at end of file'",
        "M-DIFF-MARKER-REPEATED",
    ),
    (
        "no-newline-repeated-after-counts",
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n\\ No newline at end of file\n"
        "\\ No newline at end of file\n",
        "misplaced no-newline marker: '\\\\ No newline at end of file'",
        "M-DIFF-MARKER-REPEATED-ZERO",
    ),
    (
        "no-newline-outside-hunk",
        "--- a/x.py\n+++ b/x.py\n\\ No newline at end of file\n",
        "unrecognized diff line outside hunk: '\\\\ No newline at end of file'",
        "M-DIFF-MARKER-OUTSIDE",
    ),
    (
        "backslash-outside-hunk",
        "--- a/x.py\n+++ b/x.py\n\\ bogus\n",
        "unrecognized diff line outside hunk: '\\\\ bogus'",
        "M-DIFF-MARKER-OUTSIDE",
    ),
)


@pytest.mark.parametrize(
    ("text", "message"),
    [pytest.param(text, message, id=f"{name}--{mutant}") for name, text, message, mutant in _SHAPE_MALFORMED],
)
def test_strict_parser_refuses_malformed_shapes_with_exact_text(text: str, message: str) -> None:
    """Kills the named mutant in each row with exact DiffParseError text."""
    _assert_refusal(text, message)


def test_quoted_path_trailing_backslash_and_octal_overflow_raise_exact() -> None:
    """Kills mutants: leaking ValueError or accepting malformed/overflow quoted path escapes."""
    for raw in ('"b/bad\\', '"b/\\777.py"', '"b/\\400.py"'):
        text = "--- a/x.py\n+++ " + raw + "\n"
        with pytest.raises(DiffParseError) as raised:
            changed_lines(text)
        assert str(raised.value) == f"malformed quoted diff path: {raw!r}"
