"""The core JSON door refuses non-finite constants: Infinity/NaN are not JSON.

``json.loads`` accepts those tokens by default, so a wire payload could carry one
into later ``int()``/``float()`` coercion; the door refuses them instead.
"""

from __future__ import annotations

import pytest

from crawlutron.safety.json_safe import ParseRefused, parse_json

_NONFINITE_TOKENS = ("Infinity", "-Infinity", "NaN")


@pytest.mark.parametrize("token", _NONFINITE_TOKENS)
def test_a_nonfinite_root_is_refused(token: str) -> None:
    with pytest.raises(ParseRefused, match="non-finite"):
        parse_json(token, expected=object, max_depth=5)


@pytest.mark.parametrize("token", _NONFINITE_TOKENS)
def test_a_nonfinite_object_value_is_refused(token: str) -> None:
    # Nested inside a dict: the constant is reached only by descending.
    with pytest.raises(ParseRefused, match="non-finite"):
        parse_json(f'{{"a": {token}}}', expected=dict, max_depth=5)


@pytest.mark.parametrize("token", _NONFINITE_TOKENS)
def test_a_nonfinite_list_element_is_refused(token: str) -> None:
    with pytest.raises(ParseRefused, match="non-finite"):
        parse_json(f"[1, {token}]", expected=list, max_depth=5)


def test_a_deeply_nested_nonfinite_is_still_refused() -> None:
    with pytest.raises(ParseRefused, match="non-finite"):
        parse_json('{"a": {"b": [1, {"c": NaN}]}}', expected=dict, max_depth=10)


def test_a_refusal_never_echoes_the_number_literal_it_refused() -> None:
    # The literal is attacker-controlled text; the refusal names the class only.
    hostile = "1" + "0" * 500 + "e999"
    with pytest.raises(ParseRefused) as refusal:
        parse_json(hostile, expected=object, max_depth=5)
    assert hostile not in str(refusal.value)


@pytest.mark.parametrize("text", ["1e999", "-1e999", "[1e400]", '{"a": -1e400}'])
def test_an_overflowing_number_literal_is_refused(text: str) -> None:
    # A finite-looking literal whose float value overflows to inf never reaches
    # the caller: parse_constant alone would admit it (the bypass shape).
    with pytest.raises(ParseRefused, match="non-finite"):
        parse_json(text, expected=object, max_depth=5)


@pytest.mark.parametrize("text", ["1e308", "-1e308", "1.7976931348623157e308", "-1.7976931348623157e308"])
def test_the_largest_finite_doubles_are_admitted(text: str) -> None:
    # The boundary from both sides: the max finite double stays, 1e999 refuses.
    assert parse_json(text, expected=object, max_depth=5) is not None


@pytest.mark.parametrize(
    "text",
    [
        '{"a": 1e308}',
        '{"a": -1e308}',
        '{"a": 1.5, "b": 0, "c": -7}',
        '{"a": null, "b": true}',
        '{"a": "Infinity", "b": "NaN"}',
        '{"a": "1e999"}',
    ],
)
def test_finite_and_merely_infinity_named_payloads_are_admitted(text: str) -> None:
    # Big-but-finite floats, ints, nulls and strings that spell a constant stay.
    assert parse_json(text, expected=dict, max_depth=5) is not None


def test_a_finite_float_parses_to_its_value_not_a_coerced_one() -> None:
    assert parse_json('{"a": 1e308}', expected=dict, max_depth=5) == {"a": 1e308}


def test_an_ordinary_malformed_body_is_not_a_nonfinite_refusal() -> None:
    # DISTINGUISH: an ordinary decode error keeps its own message.
    with pytest.raises(ParseRefused) as refusal:
        parse_json("{not json", expected=dict, max_depth=5)
    assert "non-finite" not in str(refusal.value)
