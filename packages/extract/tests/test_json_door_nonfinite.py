"""The extract JSON door refuses non-finite constants: Infinity/NaN are not JSON.

Same refusal as the core door (``crawlutron.safety.json_safe.parse_json``), since
core depends on extract and the leaf door cannot import back up.
"""

from __future__ import annotations

import pytest

from crawlutron_extract.json_door import JsonRefused, parse_json

_NONFINITE_TOKENS = ("Infinity", "-Infinity", "NaN")


@pytest.mark.parametrize("token", _NONFINITE_TOKENS)
def test_a_nonfinite_root_is_refused(token: str) -> None:
    with pytest.raises(JsonRefused, match="non-finite"):
        parse_json(token)


@pytest.mark.parametrize("token", _NONFINITE_TOKENS)
def test_a_nonfinite_object_value_is_refused(token: str) -> None:
    with pytest.raises(JsonRefused, match="non-finite"):
        parse_json(f'{{"a": {token}}}')


@pytest.mark.parametrize("token", _NONFINITE_TOKENS)
def test_a_nonfinite_list_element_is_refused(token: str) -> None:
    with pytest.raises(JsonRefused, match="non-finite"):
        parse_json(f"[1, {token}]")


def test_a_deeply_nested_nonfinite_is_still_refused() -> None:
    with pytest.raises(JsonRefused, match="non-finite"):
        parse_json('{"a": {"b": [1, {"c": -Infinity}]}}')


def test_the_nonfinite_refusal_is_not_a_depth_refusal() -> None:
    with pytest.raises(JsonRefused) as refusal:
        parse_json('{"a": NaN}')
    assert refusal.value.reason != "depth"


@pytest.mark.parametrize("text", ["1e999", "-1e999", "[1e400]", '{"a": -1e400}'])
def test_an_overflowing_number_literal_is_refused(text: str) -> None:
    # parse_constant never sees 1e999; the float hook is what refuses it.
    with pytest.raises(JsonRefused, match="non-finite"):
        parse_json(text)


@pytest.mark.parametrize("text", ["1e308", "-1e308", "1.7976931348623157e308"])
def test_the_largest_finite_doubles_are_admitted(text: str) -> None:
    assert parse_json(text) is not None


@pytest.mark.parametrize(
    "text",
    ['{"a": 1e308}', "[1e308, -1e308]", '{"a": null, "b": "Infinity", "c": "NaN"}', '{"a": "1e999"}'],
)
def test_finite_and_merely_infinity_named_payloads_are_admitted(text: str) -> None:
    assert parse_json(text) is not None


def test_an_ordinary_malformed_body_is_not_a_nonfinite_refusal() -> None:
    with pytest.raises(JsonRefused) as refusal:
        parse_json("{not json")
    assert "non-finite" not in str(refusal.value)
