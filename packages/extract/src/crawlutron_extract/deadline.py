"""The one document deadline owner: flag constants, shared budget predicate, note door."""

from __future__ import annotations

from collections.abc import Callable

from crawlutron_extract.limits import ExtractLimits

__all__ = ["OFFICE_DEADLINE_FLAG", "PDF_DEADLINE_FLAG", "deadline_spent", "note_deadline"]

#: Flag emitted when the PDF document deadline stopped the sweep.
PDF_DEADLINE_FLAG = "pdf_deadline_exceeded"

#: Flag emitted when the office container deadline stopped extraction.
OFFICE_DEADLINE_FLAG = "office_deadline_exceeded"


def deadline_spent(limits: ExtractLimits, now: Callable[[], float]) -> bool:
    """True once the document deadline has passed; no deadline never reads the clock."""
    return limits.deadline is not None and now() >= limits.deadline


def note_deadline(flags: list[str], flag: str) -> None:
    """Record the deadline stop once, whichever tier or loop observed it."""
    if flag not in flags:
        flags.append(flag)
