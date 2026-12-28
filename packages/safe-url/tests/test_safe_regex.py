"""Bounded-regex door: compile_bounded, match_bounded, RegexTimeout.

A hostile input against a literal pattern raises RegexTimeout (fail-closed).
"""

from __future__ import annotations

import pytest
import regex

from safe_url.safe_regex import (
    MAX_PATTERN_LENGTH,
    RegexTimeout,
    UnsafePattern,
    compile_bounded,
    compile_untrusted,
    match_bounded,
)


def test_compile_bounded_returns_regex_pattern():
    compiled = compile_bounded(r"example\.com/keep/")
    assert isinstance(compiled, regex.Pattern)


def test_compile_bounded_empty_raises():
    with pytest.raises(UnsafePattern):
        compile_bounded("")


def test_compile_bounded_overlong_raises():
    with pytest.raises(UnsafePattern):
        compile_bounded("x" * (MAX_PATTERN_LENGTH + 1))


def test_compile_bounded_bad_pattern_raises():
    with pytest.raises(UnsafePattern):
        compile_bounded("(")


def _assert_hostile_pattern_times_out() -> None:
    compiled = compile_bounded(r"(a+)+$")
    with pytest.raises(RegexTimeout):
        match_bounded(compiled, "a" * 1000 + "b")


def test_match_bounded_raises_regex_timeout_on_hostile_input():
    """Hostile input against a literal (catastrophic-backtracking) pattern
    raises RegexTimeout -- fail-closed, never hangs. Assert the refusal,
    never elapsed time (no wall-clock oracle)."""
    _assert_hostile_pattern_times_out()


def test_match_bounded_clean_pattern_still_matches():
    compiled = compile_bounded(r"example\.com/keep/")
    assert match_bounded(compiled, "https://example.com/keep/page") is not None
    assert match_bounded(compiled, "https://example.com/drop/page") is None


def test_compile_bounded_bytes_pattern_matches_bytes_input():
    compiled = compile_bounded(b"example\\.com/keep/")
    assert isinstance(compiled, regex.Pattern)
    assert match_bounded(compiled, b"https://example.com/keep/page") is not None
    assert match_bounded(compiled, b"https://example.com/drop/page") is None


def test_compile_bounded_bytes_bad_pattern_raises():
    with pytest.raises(UnsafePattern):
        compile_bounded(b"(")


def test_compile_untrusted_rejects_invalid_shapes():
    """compile_untrusted rejects the same invalid shapes as compile_bounded."""
    with pytest.raises(UnsafePattern):
        compile_untrusted("")
    with pytest.raises(UnsafePattern):
        compile_untrusted("(")
    assert compile_untrusted(None) is None


def test_compile_bounded_rejects_invalid_shapes():
    """compile_bounded rejects the same invalid shapes as compile_untrusted."""
    with pytest.raises(UnsafePattern):
        compile_bounded("")
    with pytest.raises(UnsafePattern):
        compile_bounded("(")


@pytest.mark.slow
def test_match_bounded_timeout_is_raised_not_returned():
    """match_bounded raises RegexTimeout on timeout; it never returns None
    for a timed-out match (fail-closed)."""
    _assert_hostile_pattern_times_out()


@pytest.mark.slow
def test_finditer_timeout_during_iteration_is_a_regex_timeout():
    """finditer yields lazily, so its timeout fires in the consumer's loop."""
    compiled = compile_bounded(r"(a+)+$")
    with pytest.raises(RegexTimeout):
        for _ in match_bounded(compiled, "a" * 1000 + "b", op="finditer"):
            pass


def test_finditer_yields_every_match_in_order():
    """The bounded iterator preserves finditer's matches and their order."""
    compiled = compile_bounded(r"<x>")
    found = [m.group(0) for m in match_bounded(compiled, "<x>y<x><x>", op="finditer")]
    assert found == ["<x>", "<x>", "<x>"]
