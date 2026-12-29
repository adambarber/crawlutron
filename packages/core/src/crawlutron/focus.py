"""Focus: rank discovered links by how well they match a caller's description."""

from __future__ import annotations

import logging
import math
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from safe_url.normalized_url import NormalizedUrl
from safe_url.url_redaction import redact_urls_in_text

__all__ = ["FocusCandidate", "FocusQuery", "LexicalPriority", "select_priority_batch"]

_logger = logging.getLogger(__name__)

#: BM25's term-frequency damping; length normalisation needs a corpus, not this slice.
_BM25_K1: Final[float] = 1.2

#: Field weights: anchor text is the strongest signal, then path, then query.
_ANCHOR_WEIGHT: Final[float] = 1.0
_PATH_WEIGHT: Final[float] = 0.5
_QUERY_WEIGHT: Final[float] = 0.25


class _EmptyFocusDescription(ValueError):
    """An explicitly empty focus description: no focus and empty focus differ."""


@dataclass(frozen=True, slots=True)
class FocusCandidate:
    """One discovered link as the focus scorer sees it."""

    url: NormalizedUrl
    depth: int
    anchor_text: str = ""


@dataclass(frozen=True, slots=True)
class FocusQuery:
    """Caller focus terms, normalised once at the model edge."""

    terms: tuple[str, ...]

    @classmethod
    def from_description(cls, description: str) -> FocusQuery:
        """Tokenize like the fields, dedupe in first-seen order; an empty description is refused."""
        terms: list[str] = []
        seen: set[str] = set()
        for part in _tokens(description):
            if part not in seen:
                seen.add(part)
                terms.append(part)
        if not terms:
            raise _EmptyFocusDescription("focus description is empty; omit focus to crawl everything")
        return cls(terms=tuple(terms))


class LexicalPriority:
    """BM25 term saturation over anchor, path and query.

    True IDF needs a corpus and belongs to a later post-fetch slice; this is the
    saturation half only, normalised by the query's term count into ``[0, 1]``.
    """

    def score(self, query: FocusQuery, candidate: FocusCandidate) -> float:
        """Weighted term match in ``[0, 1]``; ``0.0`` when no term matches."""
        if not query.terms:
            return 0.0
        anchor = _tokens(candidate.anchor_text)
        path = _tokens(candidate.url.path)
        url_query = _tokens(candidate.url.query)
        matched = 0.0
        for term in query.terms:
            weight = (
                _ANCHOR_WEIGHT * anchor.count(term)
                + _PATH_WEIGHT * path.count(term)
                + _QUERY_WEIGHT * url_query.count(term)
            )
            matched += weight / (weight + _BM25_K1) if weight else 0.0
        return matched / len(query.terms)


def _is_token_char(ch: str) -> bool:
    """Token char parity with old regex ``[^\\W_]+`` (regex package, Unicode).

    Underscore is excluded. Keeps letters, numbers, combining marks, connector
    punctuation, and ZWJ/ZWNJ (U+200C/U+200D) which the regex package treats as
    word chars; other format controls do not join tokens.
    """
    if ch == "_":
        return False
    if ch in ("\u200c", "\u200d"):
        return True
    cat = unicodedata.category(ch)
    return cat.startswith("L") or cat in ("Nl", "Nd", "Mn", "Mc", "Me", "Pc")


def _tokens(text: str) -> list[str]:
    """Casefolded word tokens: casefold is the only normalisation declared."""
    folded = text.casefold()
    tokens: list[str] = []
    start = -1
    for index, ch in enumerate(folded):
        if _is_token_char(ch):
            if start < 0:
                start = index
        elif start >= 0:
            tokens.append(folded[start:index])
            start = -1
    if start >= 0:
        tokens.append(folded[start:])
    return tokens


def _admitted_score(value: object) -> float | None:
    """``value`` as a finite float, or None when it is not a usable score.

    A bool is not a score, and an int beyond float's range is refused, not crashed.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def select_priority_batch[T](
    entries: Sequence[T],
    limit: int,
    *,
    priority: Callable[[T], float],
) -> tuple[list[T], list[T]]:
    """Take the ``limit`` highest-priority entries, ties in sequence order.

    Returns ``(selected, remaining)``, remaining in input order. A raising ranker
    propagates; a non-finite score refuses the batch to FIFO with one event.
    """
    ordered = list(entries)
    floor = max(0, limit)
    scores: list[float] = []
    for index, entry in enumerate(ordered):
        value = priority(entry)
        score = _admitted_score(value)
        if score is None:
            _logger.warning(
                "ranker_refused",
                extra={"index": index, "score": redact_urls_in_text(repr(value))[:200]},
            )
            return ordered[:floor], ordered[floor:]
        scores.append(score)
    order = sorted(range(len(ordered)), key=lambda index: (-scores[index], index))
    taken = order[:floor]
    chosen = set(taken)
    return [ordered[index] for index in taken], [
        entry for index, entry in enumerate(ordered) if index not in chosen
    ]
