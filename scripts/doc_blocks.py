"""Fenced-block extraction shared by the generated-document scripts."""

from __future__ import annotations


def fenced_body(document: str, header: str, fence: str) -> str:
    """The body of the first fenced block after ``header``, fence lines excluded."""
    start = document.index(header)
    opening = document.index(fence, start) + len(fence)
    closing = document.index(fence, opening)
    return document[opening:closing].strip("\n")
