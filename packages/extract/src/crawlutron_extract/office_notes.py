"""Resolve PPTX speaker-notes parts through each slide's OPC relationships."""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterator

from crawlutron_extract.deadline import OFFICE_DEADLINE_FLAG, note_deadline

__all__ = ["notes_member_name"]

_RELATIONSHIP_TAG = "<Relationship"
_NOTES_TYPE_ATTR = 'Type="'
_TARGET_ATTR = 'Target="'
_NOTES_SLIDE_SUFFIX = '/notesSlide"'


def _is_word_char(char: str) -> bool:
    return char == "_" or char.isalnum()


def _iter_relationship_tags(text: str) -> Iterator[str]:
    """Yield <Relationship ...> tags in document order (linear, no regex)."""
    pos = 0
    tag_len = len(_RELATIONSHIP_TAG)
    while True:
        start = text.find(_RELATIONSHIP_TAG, pos)
        if start == -1:
            return
        after = start + tag_len
        if after < len(text) and _is_word_char(text[after]):
            pos = start + 1
            continue
        end = after
        while end < len(text) and text[end] not in "<>":
            end += 1
        if end >= len(text) or text[end] != ">":
            pos = start + 1
            continue
        yield text[start : end + 1]
        pos = end + 1


def _attr_values(tag: str, attr: str) -> Iterator[str]:
    """Yield word-bounded double-quoted attribute values in order (linear)."""
    pos = 0
    attr_len = len(attr)
    while True:
        start = tag.find(attr, pos)
        if start == -1:
            return
        if start == 0 or not _is_word_char(tag[start - 1]):
            value_start = start + attr_len
            quote = tag.find('"', value_start)
            if quote != -1:
                yield tag[value_start:quote]
                pos = quote + 1
                continue
        pos = start + 1


def _has_notes_slide_type(tag: str) -> bool:
    """True when tag has Type=".../notesSlide" (word-bounded attr name)."""
    return any(value.endswith("/notesSlide") for value in _attr_values(tag, _NOTES_TYPE_ATTR))


def _target_attr(tag: str) -> str | None:
    """Return Target attribute value when present and non-empty."""
    for value in _attr_values(tag, _TARGET_ATTR):
        if value:
            return value
    return None


def notes_member_name(
    slide_name: str,
    read_member: Callable[[str], bytes | None],
    flags: list[str],
    deadline_hit: Callable[[], bool] | None = None,
) -> str | None:
    """Resolve the slide's notes part via its OPC rels; flag and return None on deadline."""
    rels_path = slide_name.replace("/slides/", "/slides/_rels/") + ".rels"
    rels = read_member(rels_path)
    if rels is None:
        stem = slide_name.removeprefix("ppt/slides/slide").removesuffix(".xml")
        return f"ppt/notesSlides/notesSlide{stem}.xml"
    text = rels.decode("utf-8", errors="replace")
    for tag in _iter_relationship_tags(text):
        if deadline_hit is not None and deadline_hit():
            note_deadline(flags, OFFICE_DEADLINE_FLAG)
            return None
        if not _has_notes_slide_type(tag):
            continue
        target = _target_attr(tag)
        if target is None:
            continue
        base = slide_name.rsplit("/", 1)[0]
        return posixpath.normpath(posixpath.join(base, target)).lstrip("/")
    return None
