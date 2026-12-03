"""Bounded-execution regex for attacker-influenced patterns and inputs.

The implementation lives once, here, in safe_url; core imports it from
:mod:`safe_url.safe_regex` (core → safe-url).
"""

from __future__ import annotations

import regex

type BoundedPattern = regex.Pattern[str]
DEFAULT_MATCH_TIMEOUT_SECONDS = 0.5


class RegexTimeout(TimeoutError):
    """A bounded match exceeded its wall-clock budget (probable ReDoS)."""


class UnsafePattern(ValueError):
    """A pattern was rejected structurally (empty, over-long, unparseable)."""


MAX_PATTERN_LENGTH = 256


def _compile_validated(
    pattern: str | bytes,
    *,
    max_len: int = MAX_PATTERN_LENGTH,
) -> regex.Pattern:
    """Shared compile body: validate length/parse, raise ``UnsafePattern``
    otherwise. One definition, no duplication. ``pattern`` must be non-None;
    callers guard None (only ``compile_untrusted`` admits None input)."""
    if not pattern or len(pattern) > max_len:
        raise UnsafePattern(f"pattern rejected: length {len(pattern)} > {max_len}")
    try:
        if isinstance(pattern, bytes):
            return regex.compile(pattern)
        return regex.compile(pattern)
    except regex.error as error:
        raise UnsafePattern(f"pattern rejected: {error}") from error


def compile_untrusted(
    pattern: str | None,
    *,
    max_len: int = MAX_PATTERN_LENGTH,
) -> BoundedPattern | None:
    """Compile ``pattern`` with the bounded ``regex`` engine, rejecting only
    structurally unusable input -- it deliberately does not guess which shapes are
    "pathological." Returns None for None input; raises ``UnsafePattern`` otherwise.
    """
    if pattern is None:
        return None
    return _compile_validated(pattern, max_len=max_len)


def compile_bounded(
    pattern: str | bytes,
    *,
    max_len: int = MAX_PATTERN_LENGTH,
) -> regex.Pattern:
    """Compile a literal ``pattern`` into a BoundedPattern whose match carries a
    timeout via ``match_bounded``. Raises ``UnsafePattern`` for empty, over-long,
    or unparseable input.
    """
    return _compile_validated(pattern, max_len=max_len)


def match_bounded(
    compiled: regex.Pattern,
    *args,
    op: str = "search",
    timeout: float = DEFAULT_MATCH_TIMEOUT_SECONDS,
    **kwargs,
):
    """Bounded match; raise ``RegexTimeout`` instead of hanging. Fail-closed
    (no-match), never hanging. Extra args pass through to the regex method."""
    fn = getattr(compiled, op)
    try:
        return fn(*args, timeout=timeout, **kwargs)
    except TimeoutError as error:
        raise RegexTimeout(str(error)) from error


__all__ = [
    "DEFAULT_MATCH_TIMEOUT_SECONDS",
    "MAX_PATTERN_LENGTH",
    "BoundedPattern",
    "RegexTimeout",
    "UnsafePattern",
    "compile_bounded",
    "compile_untrusted",
    "match_bounded",
]
