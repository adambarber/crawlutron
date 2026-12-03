"""Extraction size caps: every list output is capped and carries truncated."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice

__all__ = ["ExtractLimits", "RICH_TEXT_FLOOR", "apply_caps", "base_result", "empty_result", "take_pages"]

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
    max_input_bytes: int = 50_000_000
    max_dom_nodes: int = 50_000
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


def take_pages[PageT](pages: Iterable[PageT], cap: int) -> tuple[list[PageT], bool]:
    """Consume at most ``cap`` items; the flag says the source had more.

    Reading ``cap + 1`` distinguishes "exactly at the ceiling" from "over it",
    so the cap is exact on both sides and downstream work stays bounded.
    """
    kept = list(islice(pages, cap + 1))
    return kept[:cap], len(kept) > cap
