"""Focus: rank discovered links by how well they match a caller's description."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from crawlutron.safety.safe_regex import compile_bounded
from safe_url.normalized_url import NormalizedUrl

__all__ = ["FocusCandidate", "FocusQuery", "LexicalPriority", "select_priority_batch"]

#: Word runs only: a term matches a whole token, never a fragment of one.
_WORD = compile_bounded(r"[^\W_]+")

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
    parent_score: float = 0.0


@dataclass(frozen=True, slots=True)
class FocusQuery:
    """Caller focus terms, normalised once at the model edge."""

    terms: tuple[str, ...]
    min_score: float = 0.0

    @classmethod
    def from_description(cls, description: str) -> FocusQuery:
        """Casefold, split, dedupe in first-seen order; an empty description is refused."""
        terms: list[str] = []
        seen: set[str] = set()
        for part in description.casefold().split():
            if part and part not in seen:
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


def _tokens(text: str) -> list[str]:
    """Casefolded word tokens: casefold is the only normalisation declared."""
    return _WORD.findall(text.casefold())


def select_priority_batch[T](
    entries: Sequence[T],
    limit: int,
    *,
    priority: Callable[[T], float],
) -> tuple[list[T], list[T]]:
    """Take the ``limit`` highest-priority entries, ties in sequence order.

    Returns ``(selected, remaining)``; remaining keeps its input order, so a
    selection never reorders the queue it was taken from.
    """
    order = sorted(range(len(entries)), key=lambda index: (-priority(entries[index]), index))
    taken = order[: max(0, limit)]
    chosen = set(taken)
    return [entries[index] for index in taken], [
        entry for index, entry in enumerate(entries) if index not in chosen
    ]
