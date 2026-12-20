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
    """The outside bytes and local shape of one located marked block."""

    prefix: str
    suffix: str
    body: tuple[str, ...]
    ending: LineEnding
    terminated: bool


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
    prefix = "".join(_record_text(record) for record in records[:begin_index])
    suffix = "".join(_record_text(record) for record in records[end_index + 1 :])
    body = tuple(record.content for record in records[begin_index + 1 : end_index])
    begin_ending = records[begin_index].ending
    ending = begin_ending if begin_ending is not None else line_ending_of(text)
    return _LocatedBlock(prefix, suffix, body, ending, records[end_index].ending is not None)


def replace_marked_block(text: str, block: MarkedBlock, label: str) -> str:
    """Replace the marked block's lines, preserving every byte outside them."""
    located = _locate_block(text, block, label)
    rendered = located.ending.text.join((block.begin, *block.body, block.end))
    if located.terminated:
        rendered += located.ending.text
    return located.prefix + rendered + located.suffix


def assert_marked_block_preserved(original: str, rendered: str, block: MarkedBlock, label: str) -> None:
    """Refuse a marked-block rewrite that changes outside bytes or the rendered block."""
    left = _locate_block(original, block, label)
    right = _locate_block(rendered, block, label)
    if left.prefix != right.prefix or left.suffix != right.suffix:
        raise ValueError(f"{label}: bytes outside supported-versions block changed")
    if right.body != block.body or right.ending is not left.ending or right.terminated != left.terminated:
        raise ValueError(f"{label}: supported-versions block body changed")
