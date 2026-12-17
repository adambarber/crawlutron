"""Pure ATX-heading chunker over extracted markdown for RAG output.

Splits on ATX headings outside fenced code: a CommonMark subset -- setext headings,
indented code and HTML blocks are not parsed, and backtick fence info cannot hold a backtick.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Final

from crawlutron.delta import text_content_hash
from crawlutron.models.content_chunk import ContentChunk
from crawlutron.vocabulary.limits import MAX_CHUNK_CHARS, MAX_CHUNKS_PER_PAGE

__all__ = ["ChunkingResult", "chunk_id_for", "chunk_markdown"]

#: ASCII punctuation counted as its own approximate token by the heuristic.
_PUNCTUATION: Final[frozenset[str]] = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")

#: Separator between heading-path segments inside the chunk-id hash material.
_HEADING_PATH_SEPARATOR: Final[str] = "\x1f"


@dataclass(frozen=True, slots=True)
class ChunkingResult:
    """The chunks of one markdown document, with resumable truncation state."""

    chunks: tuple[ContentChunk, ...]
    truncated: bool = False
    next_offset: int | None = None


def chunk_id_for(url: str, heading_path: Sequence[str], content_hash: str) -> str:
    """The single stable chunk identity: sha256(url NUL heading_path NUL hash).
    Identical heading path+text sections under one URL share an id; ordinal and offsets disambiguate.
    """
    heading_key = _HEADING_PATH_SEPARATOR.join(heading_path)
    material = f"{url}\x00{heading_key}\x00{content_hash}"
    return sha256(material.encode("utf-8")).hexdigest()


def chunk_markdown(
    markdown: str,
    *,
    url: str,
    start_offset: int = 0,
    max_chunks: int = MAX_CHUNKS_PER_PAGE,
) -> ChunkingResult:
    """Chunk ``markdown`` by ATX heading path, resuming at ``start_offset``.
    Offsets are code-point indices; ``start_offset`` must be 0 or a prior result's
    ``next_offset``; a capped page reports the first omitted chunk's start.
    """
    if start_offset < 0:
        raise ValueError("start_offset must be >= 0")
    if max_chunks < 1:
        raise ValueError("max_chunks must be >= 1")
    sections = [section for section in _sections(markdown) if markdown[section[0] : section[1]].strip()]
    if start_offset and not any(section[0] == start_offset for section in sections):
        raise ValueError("start_offset must be 0 or a section boundary (a prior next_offset)")
    selected = [section for section in sections if section[0] >= start_offset]
    truncated = len(selected) > max_chunks
    page = selected[:max_chunks]
    next_offset = selected[max_chunks][0] if truncated else None
    chunks: list[ContentChunk] = []
    for ordinal, (start, end, heading_path) in enumerate(page):
        text = markdown[start:end]
        content_hash = text_content_hash(text)
        chunks.append(
            ContentChunk(
                chunk_id=chunk_id_for(url, heading_path, content_hash),
                heading_path=list(heading_path),
                text=text,
                char_offsets={"start": start, "end": end},
                token_count=_approximate_token_count(text),
                content_hash=content_hash,
                chunk_ordinal=ordinal,
            )
        )
    return ChunkingResult(chunks=tuple(chunks), truncated=truncated, next_offset=next_offset)


def _approximate_token_count(text: str) -> int:
    """Deterministic whitespace+punctuation token estimate; explicitly approximate.

    Each run of non-whitespace, non-punctuation characters is one token and each
    character in the ASCII punctuation table is one token. No tokenizer dependency.
    """
    count = 0
    in_word = False
    for character in text:
        if character.isspace():
            in_word = False
        elif character in _PUNCTUATION:
            in_word = False
            count += 1
        elif not in_word:
            in_word = True
            count += 1
    return count


def _lines(markdown: str) -> Iterator[tuple[int, str]]:
    """Every line with its starting character offset, keeping line endings."""
    position = 0
    length = len(markdown)
    while position < length:
        newline = markdown.find("\n", position)
        end = length if newline == -1 else newline + 1
        yield position, markdown[position:end]
        position = end


def _fence_marker(line: str) -> tuple[str, int] | None:
    """The fence char and run length when ``line`` opens or closes a code fence."""
    stripped = line.rstrip("\r\n")
    indent = 0
    while indent < len(stripped) and indent < 3 and stripped[indent] == " ":
        indent += 1
    if indent >= len(stripped) or stripped[indent] not in ("`", "~"):
        return None
    character = stripped[indent]
    run = indent
    while run < len(stripped) and stripped[run] == character:
        run += 1
    count = run - indent
    if count < 3:
        return None
    if character == "`" and "`" in stripped[run:]:
        return None
    return character, count


def _atx_heading(line: str) -> tuple[int, str] | None:
    """The ``(level, text)`` of an ATX heading line, or None for prose or ``#hashtag``."""
    content = line.rstrip("\r\n")
    indent = 0
    while indent < len(content) and indent < 3 and content[indent] == " ":
        indent += 1
    if indent >= len(content) or content[indent] != "#":
        return None
    cursor = indent
    while cursor < len(content) and content[cursor] == "#":
        cursor += 1
    level = cursor - indent
    if level > 6:
        return None
    if cursor < len(content) and content[cursor] not in (" ", "\t"):
        return None
    text = content[cursor:].strip()
    if text.endswith("#"):
        closing = len(text)
        while closing > 0 and text[closing - 1] == "#":
            closing -= 1
        if closing == 0 or text[closing - 1] in (" ", "\t"):
            text = text[:closing].strip()
    return level, text


def _preferred_break(markdown: str, start: int, limit: int) -> int:
    """The cut point at or before ``limit``, preferring paragraph, line, then space."""
    for needle in ("\n\n", "\n", " ", "\t"):
        found = markdown.rfind(needle, start, limit)
        if found != -1:
            cut = found + len(needle)
            if cut > start:
                return cut
    return limit


def _split_section(markdown: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    """Split one oversized section into adjacent pieces no longer than the budget."""
    while end - start > MAX_CHUNK_CHARS:
        cut = _preferred_break(markdown, start, start + MAX_CHUNK_CHARS)
        yield start, cut
        start = cut
    yield start, end


def _sections(markdown: str) -> Iterator[tuple[int, int, tuple[str, ...]]]:
    """Yield ``(start, end, heading_path)`` for each ATX section, splitting oversized ones."""
    sections: list[tuple[int, int, tuple[str, ...]]] = []
    stack: list[tuple[int, str]] = []
    heading_path: tuple[str, ...] = ()
    section_start = 0
    fence: tuple[str, int] | None = None
    for position, line in _lines(markdown):
        marker = _fence_marker(line)
        if fence is not None:
            if (
                marker is not None
                and marker[0] == fence[0]
                and marker[1] >= fence[1]
                and line.rstrip("\r\n").lstrip(" ").strip(fence[0] + " \t") == ""
            ):
                fence = None
            continue
        if marker is not None:
            fence = marker
            continue
        heading = _atx_heading(line)
        if heading is None:
            continue
        sections.append((section_start, position, heading_path))
        level, text = heading
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, text))
        heading_path = tuple(item for _, item in stack)
        section_start = position
    sections.append((section_start, len(markdown), heading_path))
    for start, end, path in sections:
        if end <= start:
            continue
        for piece_start, piece_end in _split_section(markdown, start, end):
            yield piece_start, piece_end, path
