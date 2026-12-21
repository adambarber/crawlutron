"""Typed unified-diff model and streaming parser for git output."""

from __future__ import annotations

import enum
from collections.abc import Iterable
from dataclasses import dataclass


class DiffLineKind(enum.Enum):
    """The three line kinds a unified hunk can carry."""

    CONTEXT = "context"
    ADDED = "added"
    DELETED = "deleted"


@dataclass(frozen=True)
class DiffLine:
    """One hunk line: its kind and content without the leading marker."""

    kind: DiffLineKind
    text: str


@dataclass(frozen=True)
class DiffHunk:
    """One unified hunk header and its exact consumed lines."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[DiffLine, ...]


@dataclass(frozen=True)
class DiffFile:
    """One file's old and new paths (None for /dev/null) and hunks."""

    old_path: str | None
    new_path: str | None
    hunks: tuple[DiffHunk, ...]


class DiffParseError(ValueError):
    """A unified diff stream could not be parsed unambiguously."""


def decode_diff_output(raw: bytes) -> str:
    """Decode git's byte output strictly, refusing non-UTF-8 as a parse failure."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise DiffParseError(f"invalid UTF-8 in git diff: {error}") from error


class _ParseState(enum.Enum):
    """Whether the parser is reading file headers or hunk body lines."""

    OUTSIDE_HUNK = "outside"
    IN_HUNK = "in_hunk"


_SRC_PREFIX = "a/"
_DST_PREFIX = "b/"
_DEV_NULL = "/dev/null"
_NO_NEWLINE = "\\ No newline at end of file"
_ASCII_DIGITS = "0123456789"
_CONTENT_MARKERS = (" ", "+", "-")
_QUOTE = '"'
_ESCAPE = "\\"
_SIMPLE_ESCAPES = {
    '"': b'"',
    "\\": b"\\",
    "a": b"\a",
    "b": b"\b",
    "f": b"\f",
    "n": b"\n",
    "r": b"\r",
    "t": b"\t",
    "v": b"\v",
}


@dataclass
class _HunkBuilder:
    """Mutable in-progress hunk that enforces the declared old and new counts."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    old_left: int
    new_left: int
    lines: list[DiffLine]
    marker_allowed: bool = False

    @classmethod
    def create(cls, old_start: int, old_count: int, new_start: int, new_count: int) -> _HunkBuilder:
        return cls(old_start, old_count, new_start, new_count, old_count, new_count, [], False)

    def zero(self) -> bool:
        """True once both declared line counts have been consumed."""
        return self.old_left == 0 and self.new_left == 0

    def consume(self, line: str) -> None:
        """Consume one hunk line, refusing overruns and misplaced markers."""
        if line.startswith(_ESCAPE):
            if line == _NO_NEWLINE:
                if not self.marker_allowed:
                    raise DiffParseError(f"misplaced no-newline marker: {line!r}")
                self.marker_allowed = False
                return
            raise DiffParseError(f"unrecognized diff line inside hunk: {line!r}")
        marker = line[:1]
        text = line[1:]
        if marker == " ":
            if self.old_left == 0 or self.new_left == 0:
                raise DiffParseError(f"hunk line exceeds declared counts: {line!r}")
            self.lines.append(DiffLine(DiffLineKind.CONTEXT, text))
            self.old_left -= 1
            self.new_left -= 1
        elif marker == "+":
            if self.new_left == 0:
                raise DiffParseError(f"hunk line exceeds declared counts: {line!r}")
            self.lines.append(DiffLine(DiffLineKind.ADDED, text))
            self.new_left -= 1
        elif marker == "-":
            if self.old_left == 0:
                raise DiffParseError(f"hunk line exceeds declared counts: {line!r}")
            self.lines.append(DiffLine(DiffLineKind.DELETED, text))
            self.old_left -= 1
        else:
            raise DiffParseError(f"unrecognized diff line inside hunk: {line!r}")
        self.marker_allowed = True

    def finish(self) -> DiffHunk:
        """Freeze the hunk, refusing a truncation with undeclared remaining lines."""
        if self.old_left or self.new_left:
            raise DiffParseError(
                f"truncated hunk: {self.old_left} old and {self.new_left} new line(s) missing"
            )
        return DiffHunk(
            self.old_start,
            self.old_count,
            self.new_start,
            self.new_count,
            tuple(self.lines),
        )


def _read_number(text: str, start: int, error: str) -> tuple[int, int]:
    """Read one ASCII decimal number from text at start."""
    end = start
    while end < len(text) and text[end] in _ASCII_DIGITS:
        end += 1
    if end == start:
        raise DiffParseError(error)
    return int(text[start:end]), end


def _parse_hunk_header(line: str) -> tuple[int, int, int, int]:
    """Walk one finite @@ header, defaulting omitted counts to 1."""
    error = f"malformed hunk header: {line!r}"
    if not line.startswith("@@ -"):
        raise DiffParseError(error)
    old_start, index = _read_number(line, 4, error)
    old_count = 1
    if line[index : index + 1] == ",":
        old_count, index = _read_number(line, index + 1, error)
    if line[index : index + 2] != " +":
        raise DiffParseError(error)
    new_start, index = _read_number(line, index + 2, error)
    new_count = 1
    if line[index : index + 1] == ",":
        new_count, index = _read_number(line, index + 1, error)
    if line[index : index + 3] != " @@":
        raise DiffParseError(error)
    remainder = line[index + 3 :]
    if remainder and not remainder.startswith(" "):
        raise DiffParseError(error)
    if old_count == 0 and new_count == 0:
        raise DiffParseError(error)
    return old_start, old_count, new_start, new_count


def _decode_quoted(raw: str) -> str:
    """Decode one git C-quoted path, refusing malformed escapes or invalid UTF-8."""
    out = bytearray()
    index = 1
    length = len(raw)
    while index < length:
        char = raw[index]
        if char == _QUOTE:
            if index != length - 1:
                raise DiffParseError(f"malformed quoted diff path: {raw!r}")
            try:
                return out.decode("utf-8")
            except UnicodeDecodeError as error:
                raise DiffParseError(f"malformed quoted diff path: invalid UTF-8 in {raw!r}") from error
        if char != _ESCAPE:
            out.extend(char.encode("utf-8"))
            index += 1
            continue
        index += 1
        if index >= length:
            raise DiffParseError(f"malformed quoted diff path: {raw!r}")
        escape = raw[index]
        if escape in _SIMPLE_ESCAPES:
            out.extend(_SIMPLE_ESCAPES[escape])
            index += 1
            continue
        if escape in "01234567":
            digits = escape
            index += 1
            while len(digits) < 3 and index < length and raw[index] in "01234567":
                digits += raw[index]
                index += 1
            value = int(digits, 8)
            if value > 0xFF:
                raise DiffParseError(f"malformed quoted diff path: {raw!r}")
            out.append(value)
            continue
        raise DiffParseError(f"malformed quoted diff path: {raw!r}")
    raise DiffParseError(f"malformed quoted diff path: {raw!r}")


def _decode_path(raw: str, prefix: str) -> str | None:
    """Decode one ---/+++ path, stripping one trailing tab only from unquoted paths."""
    if raw.startswith(_QUOTE):
        decoded = _decode_quoted(raw)
    else:
        decoded = raw[:-1] if raw.endswith("\t") else raw
    if decoded == _DEV_NULL:
        return None
    if decoded == prefix or not decoded.startswith(prefix):
        raise DiffParseError(f"malformed diff path: {raw!r}")
    return decoded[len(prefix) :]


def parse_unified_diff(lines: Iterable[str]) -> tuple[DiffFile, ...]:
    """Parse LF-split unified diff lines into typed files and hunks, streaming once."""
    files: list[DiffFile] = []
    old_path: str | None = None
    new_path: str | None = None
    has_header = False
    hunks: list[DiffHunk] = []
    hunk: _HunkBuilder | None = None
    state = _ParseState.OUTSIDE_HUNK

    def flush_file() -> None:
        nonlocal old_path, new_path, has_header, hunks
        if has_header:
            files.append(DiffFile(old_path, new_path, tuple(hunks)))
        old_path = None
        new_path = None
        has_header = False
        hunks = []

    for line in lines:
        while True:
            if state is _ParseState.IN_HUNK and hunk is not None:
                if hunk.zero():
                    if line.startswith(_ESCAPE):
                        if line == _NO_NEWLINE and hunk.marker_allowed:
                            hunk.marker_allowed = False
                            break
                        if line == _NO_NEWLINE:
                            raise DiffParseError(f"misplaced no-newline marker: {line!r}")
                        raise DiffParseError(f"unrecognized diff line inside hunk: {line!r}")
                    if line[:1] in _CONTENT_MARKERS and not line.startswith(("--- ", "+++ ")):
                        raise DiffParseError(f"hunk line exceeds declared counts: {line!r}")
                    hunks.append(hunk.finish())
                    hunk = None
                    state = _ParseState.OUTSIDE_HUNK
                    continue
                hunk.consume(line)
                break
            if line.startswith("diff --git "):
                flush_file()
            elif line.startswith("--- "):
                if has_header:
                    flush_file()
                old_path = _decode_path(line[4:], _SRC_PREFIX)
                has_header = True
            elif line.startswith("+++ "):
                new_path = _decode_path(line[4:], _DST_PREFIX)
                has_header = True
            elif line.startswith("@@"):
                if not has_header:
                    raise DiffParseError(f"hunk header without file header: {line!r}")
                old_start, old_count, new_start, new_count = _parse_hunk_header(line)
                hunk = _HunkBuilder.create(old_start, old_count, new_start, new_count)
                state = _ParseState.IN_HUNK
            elif line.startswith(_ESCAPE):
                raise DiffParseError(f"unrecognized diff line outside hunk: {line!r}")
            break
    if state is _ParseState.IN_HUNK and hunk is not None:
        hunks.append(hunk.finish())
    flush_file()
    return tuple(files)
