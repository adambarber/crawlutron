"""Extraction size caps: every list output is capped and carries truncated."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "CappedText",
    "ExtractLimits",
    "RICH_TEXT_FLOOR",
    "apply_caps",
    "base_result",
    "cap_attr",
    "depth_exceeded",
    "empty_result",
]

#: Minimum extracted body text length for quality="high" (main-content
#: element found, no lossy decode). Below this floor, quality caps at "medium".
RICH_TEXT_FLOOR: int = 200


def base_result() -> dict:
    """Skeleton of the extraction result dict: every list output starts empty."""
    return {
        "links": [],
        "frames": [],
        "forms": [],
        "tables": [],
        "truncated": False,
        "found_main": False,
        "quality_flags": [],
    }


def empty_result(reason: str, flags: list[str] | None = None) -> dict:
    """Shared empty extraction result: every field present, quality=failed."""
    result = base_result()
    result.update(
        {
            "text": "",
            "markdown": "",
            "metadata": {"refusal": reason},
            "quality_flags": flags or ["format_refused"],
        }
    )
    return result


@dataclass(frozen=True)
class ExtractLimits:
    """Caps applied to every extraction; input above max_input_bytes is refused."""

    max_text_chars: int = 100_000
    max_markdown_chars: int = 200_000
    max_links: int = 1_000
    max_frames: int = 100
    max_forms: int = 100
    max_tables: int = 50
    max_table_rows: int = 1_000
    max_table_cols: int = 100
    max_table_cell_chars: int = 10_000
    max_table_chars: int = 200_000
    max_input_bytes: int = 50_000_000
    max_dom_nodes: int = 50_000
    # Depth ceiling for both openers: DOMBuilder's node stack and the streaming pass (#1671).
    max_dom_depth: int = 50
    max_attr_chars: int = 1_000
    max_records: int = 10_000
    max_fields_per_record: int = 100
    max_zip_entries: int = 10_000
    max_zip_ratio: int = 1000
    max_zip_member_bytes: int = 1_000_000
    max_zip_inflated_bytes: int = 10_000_000
    max_pdf_pages: int = 1000
    max_pdf_page_chars: int = 50_000
    max_pdf_inflated_bytes: int = 10_000_000
    #: Monotonic instant past which the PDF sweep stops; None means unbounded (a time bound, not a size).
    deadline: float | None = None


def depth_exceeded(open_frames: int, ceiling: int) -> bool:
    """True when one more frame would cross the shared ``max_dom_depth`` ceiling.

    The one predicate both openers read: ``DOMBuilder``'s node stack and the
    streaming pass's open start-tag frames, so the ceiling governs both alike.
    """
    return open_frames >= ceiling


def cap_attr(value: str, limits: ExtractLimits) -> str:
    """Truncate one attribute value at ``max_attr_chars``.

    The one capper for every attr-shaped sink, so a new collector cannot copy
    an attribute past the documented ceiling.
    """
    return value[: limits.max_attr_chars] if len(value) > limits.max_attr_chars else value


class CappedText:
    """Streams collapsed text into a capped buffer with exact split-join semantics."""

    def __init__(self, cap: int) -> None:
        self._cap = cap
        self._parts: list[str] = []
        self._length = 0
        self._last_ws = False
        self._has_token = False
        self.capped = False

    def append(self, text: str) -> None:
        if self.capped or not text:
            return
        tokens = text.split()
        if not tokens:
            self._last_ws = True
            return
        separator = self._last_ws or text[0].isspace()
        for index, token in enumerate(tokens):
            if self._has_token and (index > 0 or separator):
                token = " " + token
            remaining = self._cap - self._length
            if len(token) > remaining:
                if remaining > 0:
                    self._parts.append(token[:remaining])
                    self._length += remaining
                self.capped = True
                self._has_token = True
                return
            self._parts.append(token)
            self._length += len(token)
            self._has_token = True
        self._last_ws = text[-1].isspace()

    def result(self) -> str:
        return "".join(self._parts)


def apply_caps(
    text: str,
    limits: ExtractLimits,
    flags: list[str] | None = None,
) -> tuple[str, bool]:
    """Cap text at max_text_chars, recording truncation in flags when given."""
    truncated = False
    if len(text) > limits.max_text_chars:
        text = text[: limits.max_text_chars]
        truncated = True
        if flags is not None:
            flags.append("text_capped")
    return text, truncated
