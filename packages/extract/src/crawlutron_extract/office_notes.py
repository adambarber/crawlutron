"""Resolve PPTX speaker-notes parts through each slide's OPC relationships."""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterator

from crawlutron_extract.deadline import OFFICE_DEADLINE_FLAG, note_deadline
from safe_url.safe_regex import compile_bounded, match_bounded

__all__ = ["notes_member_name"]

_RELATIONSHIP_TAG_RE = compile_bounded(r"<Relationship\b[^<>]*/?>")
_NOTES_REL_TYPE_RE = compile_bounded(r'\bType="[^"]*/notesSlide"')
_TARGET_ATTR_RE = compile_bounded(r'\bTarget="([^"]+)"')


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
    for relation in match_bounded(_RELATIONSHIP_TAG_RE, text, op="finditer"):
        if deadline_hit is not None and deadline_hit():
            note_deadline(flags, OFFICE_DEADLINE_FLAG)
            return None
        tag = relation.group(0)
        if not match_bounded(_NOTES_REL_TYPE_RE, tag):
            continue
        target = match_bounded(_TARGET_ATTR_RE, tag)
        if isinstance(target, Iterator):
            continue
        if target:
            base = slide_name.rsplit("/", 1)[0]
            return posixpath.normpath(posixpath.join(base, target.group(1))).lstrip("/")
    return None
