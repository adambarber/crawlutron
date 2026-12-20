"""Line records and marked-block rewriting: one byte-exact line model for text files."""

from __future__ import annotations

import enum
from dataclasses import dataclass


class LineEnding(enum.Enum):
    """The two line terminators a text document can carry."""

    LF = "lf"
    CRLF = "crlf"

    @property
    def text(self) -> str:
        """The terminator text this ending spells."""
        return "\n" if self is LineEnding.LF else "\r\n"


@dataclass(frozen=True)
class LineRecord:
    """One line's content and terminator; None means a final unterminated line."""

    content: str
    ending: LineEnding | None


def split_line_records(text: str) -> tuple[LineRecord, ...]:
    """Split on newline only, recognizing CRLF and keeping lone CR in line content."""
    records: list[LineRecord] = []
    start = 0
    index = 0
    length = len(text)
    while index < length:
        if text[index] == "\n":
            if index > start and text[index - 1] == "\r":
                records.append(LineRecord(text[start : index - 1], LineEnding.CRLF))
            else:
                records.append(LineRecord(text[start:index], LineEnding.LF))
            start = index + 1
        index += 1
    if start < length:
        records.append(LineRecord(text[start:], None))
    return tuple(records)


def line_ending_of(text: str) -> LineEnding:
    """The first terminator's ending in text; LF when text carries no terminator."""
    newline = text.find("\n")
    if newline > 0 and text[newline - 1] == "\r":
        return LineEnding.CRLF
    return LineEnding.LF


def _record_text(record: LineRecord) -> str:
    """One record's exact bytes."""
    return record.content if record.ending is None else record.content + record.ending.text


@dataclass(frozen=True)
class MarkedBlock:
    """One marked block: exact marker lines and the body lines between them."""

    begin: str
    end: str
    body: tuple[str, ...]


@dataclass(frozen=True)
class _LocatedBlock:
    """The raw line records around and inside one located marked block."""

    prefix: tuple[LineRecord, ...]
    suffix: tuple[LineRecord, ...]
    begin: LineRecord
    body: tuple[LineRecord, ...]
    end: LineRecord


def _locate_block(text: str, block: MarkedBlock, label: str) -> _LocatedBlock:
    """Locate the single ordered marked block, refusing absent or repeated markers."""
    records = split_line_records(text)
    begins = [index for index, record in enumerate(records) if record.content == block.begin]
    ends = [index for index, record in enumerate(records) if record.content == block.end]
    if len(begins) != 1 or len(ends) != 1:
        raise ValueError(f"{label} must carry exactly one supported-versions block")
    begin_index, end_index = begins[0], ends[0]
    if end_index < begin_index:
        raise ValueError(f"{label} supported-versions block ends before it begins")
    return _LocatedBlock(
        records[:begin_index],
        records[end_index + 1 :],
        records[begin_index],
        records[begin_index + 1 : end_index],
        records[end_index],
    )


def replace_marked_block(text: str, block: MarkedBlock, label: str) -> str:
    """Replace the marked block's lines, preserving every byte outside them."""
    located = _locate_block(text, block, label)
    ending = located.begin.ending or line_ending_of(text)
    rendered = ending.text.join((block.begin, *block.body, block.end))
    if located.end.ending is not None:
        rendered += ending.text
    prefix = "".join(_record_text(record) for record in located.prefix)
    suffix = "".join(_record_text(record) for record in located.suffix)
    return prefix + rendered + suffix


def assert_marked_block_preserved(original: str, rendered: str, block: MarkedBlock, label: str) -> None:
    """Refuse a marked-block rewrite that changes outside bytes or the rendered block."""
    left = _locate_block(original, block, label)
    right = _locate_block(rendered, block, label)
    if left.prefix != right.prefix or left.suffix != right.suffix:
        raise ValueError(f"{label}: bytes outside supported-versions block changed")
    ending = left.begin.ending or line_ending_of(original)
    expected_begin = LineRecord(block.begin, ending)
    expected_body = tuple(LineRecord(line, ending) for line in block.body)
    expected_end = LineRecord(block.end, left.end.ending)
    if (right.begin, right.body, right.end) != (expected_begin, expected_body, expected_end):
        raise ValueError(f"{label}: supported-versions block body changed")
