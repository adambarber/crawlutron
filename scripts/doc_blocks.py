"""Fenced-block extraction shared by the generated-document scripts."""

from __future__ import annotations


def bounds_or_problem(
    document: str, header: str, fence: str
) -> tuple[tuple[int, int], None] | tuple[None, str]:
    """The first fenced block's bounds, or a problem string on failure."""
    try:
        start = document.index(header)
    except ValueError:
        return None, f"missing {header!r}"
    try:
        opening = document.index(fence, start) + len(fence)
    except ValueError:
        return None, "fence is missing"
    try:
        closing = document.index(fence, opening)
    except ValueError:
        return None, "fence is missing"
    return (opening, closing), None


def fenced_body(document: str, header: str, fence: str) -> str | None:
    """The body of the first fenced block after ``header``, fence lines excluded.

    Returns ``None`` when the header or fence is not found.
    """
    bounds, _problem = bounds_or_problem(document, header, fence)
    return None if bounds is None else document[bounds[0] : bounds[1]].strip("\n")


def replace_fenced_body(document: str, header: str, fence: str, body: str) -> str | None:
    """``document`` with the first fenced block after ``header`` replaced by ``body``.

    Returns ``None`` when the header or fence is not found.
    """
    bounds, _problem = bounds_or_problem(document, header, fence)
    if bounds is None:
        return None
    return document[: bounds[0]] + "\n" + body.strip("\n") + "\n" + document[bounds[1] :]
