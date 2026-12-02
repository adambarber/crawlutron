"""Fenced-block extraction shared by the generated-document scripts."""

from __future__ import annotations


def _bounds(document: str, header: str, fence: str) -> tuple[int, int]:
    """The first fenced block's body bounds after ``header``: ``(opening, closing)``."""
    start = document.index(header)
    opening = document.index(fence, start) + len(fence)
    closing = document.index(fence, opening)
    return opening, closing


def fenced_body(document: str, header: str, fence: str) -> str:
    """The body of the first fenced block after ``header``, fence lines excluded."""
    opening, closing = _bounds(document, header, fence)
    return document[opening:closing].strip("\n")


def replace_fenced_body(document: str, header: str, fence: str, body: str) -> str:
    """``document`` with the first fenced block after ``header`` replaced by ``body``."""
    opening, closing = _bounds(document, header, fence)
    return document[:opening] + "\n" + body.strip("\n") + "\n" + document[closing:]
