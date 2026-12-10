"""CPython's int/str digit cap must not escape the JSON doors as a raw ValueError.

A door that only catches decode errors lets a hostile literal crash its caller.
"""

from __future__ import annotations

import sys

import pytest

from crawlutron.safety.json_safe import ParseRefused, parse_json
from crawlutron.search.providers import SearchProviderError, parse_provider_json


def _int_str_digit_cap() -> int:
    """The int<->str digit cap, re-derived from the live interpreter.

    ``sys.int_info`` declares CPython's default; ``0`` would mean no cap at all.
    """
    cap = sys.int_info.default_max_str_digits
    assert cap > 0, "the boundary rows need a finite cap to straddle"
    # Control, never absorb: an ambient override fails here instead of skewing rows.
    assert sys.get_int_max_str_digits() == cap, "PYTHONINTMAXSTRDIGITS is overriding the cap"
    return cap


_CAP = _int_str_digit_cap()
_BOUNDARY = "1" * _CAP
_HOSTILE = "1" * (_CAP + 1)


def test_a_hostile_huge_int_literal_is_refused_not_a_value_error() -> None:
    with pytest.raises(ParseRefused):
        parse_json(_HOSTILE, expected=object, max_depth=5)


def test_a_huge_int_nested_in_a_container_is_refused() -> None:
    # The cap fires while descending, not only at the root.
    with pytest.raises(ParseRefused):
        parse_json(f'{{"a": [{_HOSTILE}]}}', expected=dict, max_depth=5)


def test_an_int_at_the_cpython_digit_boundary_is_admitted() -> None:
    value = parse_json(_BOUNDARY, expected=int, max_depth=5)
    assert isinstance(value, int)
    assert len(str(value)) == len(_BOUNDARY)


def test_an_int_at_the_boundary_inside_an_object_is_admitted() -> None:
    payload = parse_json('{"n": ' + _BOUNDARY + "}", expected=dict, max_depth=5)
    assert isinstance(payload, dict)
    assert len(str(payload["n"])) == len(_BOUNDARY)


def test_the_refusal_type_is_not_a_value_error() -> None:
    # The hostile-int arm catches ValueError; ParseRefused staying outside that
    # hierarchy is what keeps a legitimate non-finite refusal from being swallowed.
    assert not issubclass(ParseRefused, ValueError)


def test_a_provider_body_with_a_hostile_int_is_a_provider_error() -> None:
    with pytest.raises(SearchProviderError):
        parse_provider_json(_HOSTILE)
