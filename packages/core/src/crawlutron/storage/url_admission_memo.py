"""Owns the URL-admission memo: one entry per (raw, policy, private-target decision).

It lives beside the stores that read it rather than inside one of them, so the bound
and its size are readable doors rather than a private attribute of a collections module.
"""

from __future__ import annotations

from functools import lru_cache

from crawlutron.runtime import process_state
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none

__all__ = ["ADMISSION_MEMO_BOUND", "admission_memo_size", "admit_url"]

#: The memo's entry bound, in admissions: one per distinct URL identity a crawl reads.
ADMISSION_MEMO_BOUND = 4096


#: The private-target decision is a key input: it flips at runtime and a refusal is
#: memoized too, so a newer decision reaches a new entry, never the stale answer.
@lru_cache(maxsize=ADMISSION_MEMO_BOUND)
def admit_url(raw: str, policy: HostPolicy, _private_targets: bool) -> NormalizedUrl | None:
    """Admit ``raw`` once per (raw, policy, private-target decision); repeats read the memo."""
    return admit_or_none(raw, policy=policy)


def admission_memo_size() -> int:
    """How many admissions the memo holds right now: its bound's read door."""
    return int(admit_url.cache_info().currsize)


def _reset() -> None:
    """Drop every memoized admission (process reset and test isolation)."""
    admit_url.cache_clear()


def _has() -> bool:
    """Whether the memo holds any entry right now."""
    return admit_url.cache_info().currsize > 0


process_state.register(__name__, _reset, _has)
