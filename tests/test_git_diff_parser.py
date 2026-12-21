"""Public parser rows for the typed unified-diff state machine."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from scripts.coverage_own_diff import changed_lines
from scripts.git_diff import (
    DiffFile,
    DiffHunk,
    DiffLine,
    DiffLineKind,
    parse_unified_diff,
)

NO_NEWLINE = "\\ No newline at end of file"
_HEADER = ["--- a/x.py", "+++ b/x.py"]


def _assert_diff(lines: list[str], expected: DiffFile, changed: dict[str, set[int]]) -> None:
    assert parse_unified_diff(lines) == (expected,)
    assert changed_lines("\n".join(lines)) == changed


def test_parse_returns_typed_records_and_keeps_header_like_content_in_hunk() -> None:
    """Kills mutant M-DIFF-HUNK-STATE: headers are recognized only outside a hunk."""
    lines = [
        "diff --git a/x.py b/x.py",
        "index 1..2 100644",
        "--- a/x.py",
        "+++ b/x.py",
        "@@ -1,2 +1,3 @@ def section",
        " context",
        "-old",
        "+added",
        "+++ b/other.py",
    ]
    expected = DiffFile(
        "x.py",
        "x.py",
        (
            DiffHunk(
                1,
                2,
                1,
                3,
                (
                    DiffLine(DiffLineKind.CONTEXT, "context"),
                    DiffLine(DiffLineKind.DELETED, "old"),
                    DiffLine(DiffLineKind.ADDED, "added"),
                    DiffLine(DiffLineKind.ADDED, "++ b/other.py"),
                ),
            ),
        ),
    )
    _assert_diff(lines, expected, {"x.py": {2, 3}})


def test_deleted_and_dev_null_header_spellings_inside_hunk_stay_content() -> None:
    """Kills mutant M-DIFF-HUNK-STATE: deleted '---' and added '/dev/null' stay hunk content."""
    lines = [
        *_HEADER,
        "@@ -2,2 +1,2 @@",
        "--- a/other.py",
        "-old",
        "+++ /dev/null",
        "+new",
    ]
    expected = DiffFile(
        "x.py",
        "x.py",
        (
            DiffHunk(
                2,
                2,
                1,
                2,
                (
                    DiffLine(DiffLineKind.DELETED, "-- a/other.py"),
                    DiffLine(DiffLineKind.DELETED, "old"),
                    DiffLine(DiffLineKind.ADDED, "++ /dev/null"),
                    DiffLine(DiffLineKind.ADDED, "new"),
                ),
            ),
        ),
    )
    _assert_diff(lines, expected, {"x.py": {1, 2}})


def test_context_line_spelling_a_file_header_stays_context_and_quiet() -> None:
    """Kills mutant M-DIFF-HUNK-STATE: a context line is never re-read as a file header."""
    lines = [*_HEADER, "@@ -1 +1 @@", " +++ b/other.py"]
    parsed = parse_unified_diff(lines)
    assert parsed == (
        DiffFile(
            "x.py",
            "x.py",
            (DiffHunk(1, 1, 1, 1, (DiffLine(DiffLineKind.CONTEXT, "+++ b/other.py"),)),),
        ),
    )
    assert changed_lines("\n".join(lines)) == {"x.py": set()}


@pytest.mark.parametrize(
    ("old_line", "new_line", "expected_old", "expected_new"),
    [
        ("--- a/utils/caf\u00e9.py", "+++ b/utils/caf\u00e9.py", "utils/caf\u00e9.py", "utils/caf\u00e9.py"),
        (
            "--- a/utils/space name.py\t",
            "+++ b/utils/space name.py\t",
            "utils/space name.py",
            "utils/space name.py",
        ),
        (
            r'--- "a/utils/line\nbreak.py"',
            r'+++ "b/utils/line\nbreak.py"',
            "utils/line\nbreak.py",
            "utils/line\nbreak.py",
        ),
        (
            r'--- "a/utils/back\\slash.py"',
            r'+++ "b/utils/back\\slash.py"',
            "utils/back\\slash.py",
            "utils/back\\slash.py",
        ),
        (
            r'--- "a/utils/quote\"name.py"',
            r'+++ "b/utils/quote\"name.py"',
            'utils/quote"name.py',
            'utils/quote"name.py',
        ),
        (
            r'--- "a/utils/tab\tname.py"',
            r'+++ "b/utils/tab\tname.py"',
            "utils/tab\tname.py",
            "utils/tab\tname.py",
        ),
        (
            r'--- "a/utils/escape\b\f\v\r.py"',
            r'+++ "b/utils/escape\b\f\v\r.py"',
            "utils/escape\b\f\v\r.py",
            "utils/escape\b\f\v\r.py",
        ),
        (
            r'--- "a/utils/caf\303\251.py"',
            r'+++ "b/utils/caf\303\251.py"',
            "utils/caf\u00e9.py",
            "utils/caf\u00e9.py",
        ),
        ("--- /dev/null", "+++ b/utils/new.py", None, "utils/new.py"),
        ("--- a/utils/gone.py", "+++ /dev/null", "utils/gone.py", None),
    ],
    ids=[
        "non-ascii",
        "space-trailing-tab",
        "quoted-newline",
        "quoted-backslash",
        "quoted-quote",
        "quoted-tab",
        "quoted-controls",
        "quoted-octal-utf8",
        "dev-null-old",
        "dev-null-new",
    ],
)
def test_paths_decode_exactly(
    old_line: str,
    new_line: str,
    expected_old: str | None,
    expected_new: str | None,
) -> None:
    """Kills mutant M-DIFF-QUOTED: one helper decodes plain, space, C-quoted and null paths."""
    parsed = parse_unified_diff([old_line, new_line])
    assert parsed == (DiffFile(expected_old, expected_new, ()),)


def test_dev_null_added_and_deleted_paths_project_changed_lines() -> None:
    """Kills mutant M-DIFF-DELETE-AS-ADD: /dev/null deletions add no touched file or line."""
    added = "\n".join(["--- /dev/null", "+++ b/utils/new.py", "@@ -0,0 +1 @@", "+X = 1"])
    assert changed_lines(added) == {"utils/new.py": {1}}
    deleted = "\n".join(["--- a/utils/gone.py", "+++ /dev/null", "@@ -1 +0,0 @@", "-GONE = 1"])
    assert parse_unified_diff(deleted.split("\n")) == (
        DiffFile(
            "utils/gone.py",
            None,
            (DiffHunk(1, 1, 0, 0, (DiffLine(DiffLineKind.DELETED, "GONE = 1"),)),),
        ),
    )
    assert changed_lines(deleted) == {}


def test_hunk_header_omitted_counts_and_multiple_hunks() -> None:
    """Kills mutant M-DIFF-COUNTS: omitted counts default to 1 and hunks restart cleanly."""
    text = "\n".join(
        [
            *_HEADER,
            "@@ -1 +4 @@",
            "-a",
            "+b",
            "@@ -10,0 +20,2 @@",
            "+c",
            "+d",
        ]
    )
    assert parse_unified_diff(text.split("\n")) == (
        DiffFile(
            "x.py",
            "x.py",
            (
                DiffHunk(
                    1,
                    1,
                    4,
                    1,
                    (DiffLine(DiffLineKind.DELETED, "a"), DiffLine(DiffLineKind.ADDED, "b")),
                ),
                DiffHunk(
                    10,
                    0,
                    20,
                    2,
                    (DiffLine(DiffLineKind.ADDED, "c"), DiffLine(DiffLineKind.ADDED, "d")),
                ),
            ),
        ),
    )
    assert changed_lines(text) == {"x.py": {4, 20, 21}}


def test_lf_only_line_splitting_keeps_cr_u2028_and_crlf_content() -> None:
    """Kills mutant M-DIFF-SPLITLINES: CR, U+2028 and CRLF stay inside LF-split lines."""
    text = "--- a/x.py\n+++ b/x.py\n@@ -1,0 +1,3 @@\n+one\r\n+two\u2028three\n+four\rmore\n"
    parsed = parse_unified_diff(text.split("\n"))
    assert parsed == (
        DiffFile(
            "x.py",
            "x.py",
            (
                DiffHunk(
                    1,
                    0,
                    1,
                    3,
                    (
                        DiffLine(DiffLineKind.ADDED, "one\r"),
                        DiffLine(DiffLineKind.ADDED, "two\u2028three"),
                        DiffLine(DiffLineKind.ADDED, "four\rmore"),
                    ),
                ),
            ),
        ),
    )
    assert changed_lines(text) == {"x.py": {1, 2, 3}}


def test_no_newline_markers_consume_zero_lines() -> None:
    """Kills mutant: counting a backslash no-newline marker as a hunk content line."""
    lines = [
        *_HEADER,
        "@@ -1 +1,2 @@",
        "-old",
        NO_NEWLINE,
        "+new",
        NO_NEWLINE,
        "+final",
        NO_NEWLINE,
    ]
    expected = DiffFile(
        "x.py",
        "x.py",
        (
            DiffHunk(
                1,
                1,
                1,
                2,
                (
                    DiffLine(DiffLineKind.DELETED, "old"),
                    DiffLine(DiffLineKind.ADDED, "new"),
                    DiffLine(DiffLineKind.ADDED, "final"),
                ),
            ),
        ),
    )
    _assert_diff(lines, expected, {"x.py": {1, 2}})


def _counted(lines: list[str], counter: list[int]) -> Iterator[str]:
    for line in lines:
        counter[0] += 1
        yield line


def test_parse_is_single_pass_streaming_with_linear_consumption() -> None:
    """Kills mutant: re-reading or materializing a growing prefix per hunk line."""
    sizes = (50, 100)
    consumed: list[int] = []
    for count in sizes:
        lines = [*_HEADER, f"@@ -1,0 +1,{count} @@", *(f"+line{i}" for i in range(count))]
        counter = [0]
        files = parse_unified_diff(_counted(lines, counter))
        consumed.append(counter[0])
        assert len(files) == 1
        assert len(files[0].hunks[0].lines) == count
    assert consumed == [size + 3 for size in sizes]
    assert consumed[1] - 3 == 2 * (consumed[0] - 3)


def test_parse_empty_stream_and_metadata_only_stream_are_quiet() -> None:
    """Kills mutant: requiring a file record for an empty or metadata-only diff."""
    assert parse_unified_diff([]) == ()
    assert parse_unified_diff(["diff --git a/x.bin b/x.bin", "Binary files differ"]) == ()


def test_multiple_file_headers_without_diff_git_flush_earlier_file() -> None:
    """Kills mutant: not flushing the previous file when a second --- header arrives."""
    lines = [
        "--- a/x.py",
        "+++ b/x.py",
        "@@ -1 +1 @@",
        "-a",
        "+b",
        "--- a/y.py",
        "+++ b/y.py",
        "@@ -1 +1 @@",
        "-c",
        "+d",
    ]
    assert parse_unified_diff(lines) == (
        DiffFile(
            "x.py",
            "x.py",
            (
                DiffHunk(
                    1,
                    1,
                    1,
                    1,
                    (DiffLine(DiffLineKind.DELETED, "a"), DiffLine(DiffLineKind.ADDED, "b")),
                ),
            ),
        ),
        DiffFile(
            "y.py",
            "y.py",
            (
                DiffHunk(
                    1,
                    1,
                    1,
                    1,
                    (DiffLine(DiffLineKind.DELETED, "c"), DiffLine(DiffLineKind.ADDED, "d")),
                ),
            ),
        ),
    )
    assert changed_lines("\n".join(lines)) == {"x.py": {1}, "y.py": {1}}
