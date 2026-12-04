"""Counted-work instrument for the office scan bounds.

A duration is host-speed measurement wearing a test's clothes; these verdicts count work.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from safe_url.safe_regex import RegexTimeout

#: Doubling the input may at most double the counted work units.
MAX_WORK_GROWTH = 2

Span = tuple[int, int, str]
Scan = Callable[..., Iterator[Span]]


class YieldLedger:
    """Counts the spans one scan yields: the cursor's advance is the work."""

    def __init__(self) -> None:
        self.count = 0

    def wrap(self, scan: Scan) -> Scan:
        """A scan that records one unit per span the original yields."""

        def counted(text: str, tag: str, *, word_bounded: bool = False) -> Iterator[Span]:
            for span in scan(text, tag, word_bounded=word_bounded):
                self.count += 1
                yield span

        return counted


def assert_work_doubles_once(n_work: int, double_work: int, label: str) -> None:
    """Doubling the input must double the counted work, never skip it."""
    assert n_work > 0, f"{label}: the row counted no work at all"
    assert double_work <= MAX_WORK_GROWTH * n_work, f"{label}: {n_work} work units at n, {double_work} at 2n"


def assert_completes(run: Callable[[], object], label: str) -> None:
    """The scan must finish under its production bound; truncation is the red."""
    try:
        run()
    except RegexTimeout as truncated:
        raise AssertionError(f"{label}: the scan truncated instead of finishing") from truncated


def count_spans(scan: Scan, text: str, tag: str, word_bounded: bool) -> int:
    """Spans one scan yields for ``text``: a scan that finds nothing counts zero."""
    return sum(1 for _ in scan(text, tag, word_bounded=word_bounded))
