"""Fast validation contract for the core JSON doors: decode once, then one stack walk."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from typing import SupportsIndex

import pytest

from crawlutron.safety.json_safe import (
    MAX_JSON_INPUT_BYTES,
    DepthRefused,
    ParseRefused,
    dump_json,
    parse_json,
    parse_stored_json,
)


class _CountingText(str):
    """A str subclass counting Python character iteration and indexing."""

    iterations = 0
    indexings = 0

    def __iter__(self) -> Iterator[str]:
        type(self).iterations += 1
        return super().__iter__()

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        type(self).indexings += 1
        return super().__getitem__(key)


class _HiddenText(str):
    """A str subclass whose Python character walk sees an empty payload."""

    def __iter__(self) -> Iterator[str]:
        return iter("")


def test_counting_str_subclass_sees_zero_python_character_walks() -> None:
    """B1: the doors never iterate or index the raw text character by character."""
    _CountingText.iterations = 0
    _CountingText.indexings = 0
    text = _CountingText('{"a": [1, 2, 3]}')
    assert parse_json(text, expected=dict, max_depth=5) == {"a": [1, 2, 3]}
    assert parse_stored_json(text) == {"a": [1, 2, 3]}
    assert _CountingText.iterations == 0
    assert _CountingText.indexings == 0


def test_stored_depth_boundary_fifty_is_inclusive() -> None:
    """B2: the stored door admits depth 50 and refuses depth 51."""
    at_bound = "[" * 50 + "0" + "]" * 50
    over_bound = "[" * 51 + "0" + "]" * 51
    assert parse_stored_json(at_bound) == json.loads(at_bound)
    with pytest.raises(DepthRefused, match="stored JSON depth exceeds 50"):
        parse_stored_json(over_bound)


def test_parse_json_depth_boundary_fifty_is_inclusive() -> None:
    """B2: parse_json admits 50 nested containers and refuses 51."""
    at_bound = "[" * 50 + "0" + "]" * 50
    assert parse_json(at_bound, expected=list, max_depth=50) is not None
    over_bound = "[" * 51 + "0" + "]" * 51
    with pytest.raises(DepthRefused, match="max_depth"):
        parse_json(over_bound, expected=list, max_depth=50)


def test_root_container_is_depth_one_and_scalar_is_depth_zero() -> None:
    """B2: containers start at depth 1; a scalar root is admitted at max_depth 0."""
    assert parse_json("7", expected=int, max_depth=0) == 7
    with pytest.raises(DepthRefused):
        parse_json("[]", expected=list, max_depth=0)
    assert parse_json("[]", expected=list, max_depth=1) == []
    with pytest.raises(DepthRefused):
        parse_json('{"a": {}}', expected=dict, max_depth=1)
    with pytest.raises(DepthRefused):
        parse_json("7", expected=int, max_depth=-1)


def test_recursion_backstop_maps_to_depth_refusal_on_both_doors() -> None:
    """B3: 100k brackets exhaust the decoder stack and become a depth refusal."""
    hidden = _HiddenText("[" * 100_000 + "]" * 100_000)
    with pytest.raises(DepthRefused, match="max_depth"):
        parse_json(hidden, expected=object, max_depth=50)
    deep = "[" * 100_000 + "]" * 100_000
    with pytest.raises(DepthRefused, match="parser's stack"):
        parse_stored_json(deep)


def test_stored_door_checks_nested_and_key_surrogates_and_admits_a_pair() -> None:
    """B4: the stack walk checks dict keys and nested strings; a valid pair stays quiet."""
    for raw in (r'"\ud800"', r'{"a": ["\ud800"]}', r'{"\ud800": 1}'):
        with pytest.raises(ParseRefused, match="surrogate"):
            parse_stored_json(raw)
    assert parse_stored_json(r'{"a": "\ud83d\ude00"}') == {"a": "\U0001f600"}


@pytest.mark.parametrize("raw", ["NaN", '{"a": -Infinity}', "[1, 1e999]"])
def test_nonfinite_stored_values_stay_parse_refusals(raw: str) -> None:
    """B5: the stored door keeps its non-finite refusal hook."""
    with pytest.raises(ParseRefused, match="non-finite"):
        parse_stored_json(raw)


@pytest.mark.parametrize("raw", ["Infinity", '{"deep": {"n": NaN}}'])
def test_nonfinite_parse_json_values_stay_parse_refusals(raw: str) -> None:
    """B5: root, nested and deep non-finite tokens stay ParseRefused."""
    with pytest.raises(ParseRefused, match="non-finite"):
        parse_json(raw, expected=object, max_depth=10)


@pytest.mark.parametrize("raw", ["1.7976931348623157e308", '{"n": -1.7976931348623157e308}'])
def test_largest_finite_double_is_admitted_by_both_doors(raw: str) -> None:
    """B5: the maximum finite double stays admitted."""
    assert parse_stored_json(raw) == json.loads(raw)
    assert parse_json(raw, expected=object, max_depth=10) == json.loads(raw)


def test_non_ascii_byte_cap_counts_utf8_bytes_not_characters() -> None:
    """B6: a payload under the character cap but over the byte cap is refused."""
    text = '"' + "\u00e9" * (MAX_JSON_INPUT_BYTES // 2 + 1) + '"'
    assert len(text) < MAX_JSON_INPUT_BYTES < len(text.encode("utf-8"))
    with pytest.raises(ParseRefused, match="byte cap"):
        parse_json(text, expected=str, max_depth=5)


def test_non_ascii_payload_under_the_byte_cap_is_admitted() -> None:
    """B6: valid multi-byte text under the byte cap decodes and validates."""
    payload = '{"k": "caf\u00e9"}'
    assert parse_json(payload, expected=dict, max_depth=2) == {"k": "caf\u00e9"}


def test_raw_lone_surrogate_text_is_refused_by_the_encode_arm() -> None:
    """B6: raw unencodable text is refused at the byte-cap encode."""
    lone = '"' + chr(0xDC00) + '"'
    assert not lone.isascii()
    with pytest.raises(ParseRefused, match="surrogate"):
        parse_json(lone, expected=str, max_depth=0)


def test_malformed_contract_differs_between_the_two_doors() -> None:
    """B7: parse_json maps malformed JSON to ParseRefused; stored propagates it."""
    with pytest.raises(ParseRefused, match="not valid JSON"):
        parse_json("{bad", expected=dict, max_depth=5)
    with pytest.raises(json.JSONDecodeError):
        parse_stored_json("{bad")


def test_huge_int_value_error_is_refused_in_parse_and_propagates_stored() -> None:
    """B7: CPython's digit-cap ValueError is wrapped by parse_json only."""
    hostile = "9" * (sys.get_int_max_str_digits() + 1)
    with pytest.raises(ParseRefused, match="not valid JSON"):
        parse_json(hostile, expected=int, max_depth=5)
    with pytest.raises(ValueError) as raised:
        parse_stored_json(hostile)
    assert not isinstance(raised.value, json.JSONDecodeError)


def test_decode_first_precedence_malformed_over_depth_is_not_depth_refused() -> None:
    """DISTINGUISH: malformed over-limit input fails as malformed; valid over-limit as depth."""
    malformed_over = "[" * 51 + "x"
    with pytest.raises(ParseRefused) as parse_error:
        parse_json(malformed_over, expected=list, max_depth=50)
    assert not isinstance(parse_error.value, DepthRefused)
    assert "not valid JSON" in str(parse_error.value)
    with pytest.raises(json.JSONDecodeError):
        parse_stored_json(malformed_over)
    valid_over = "[" * 51 + "0" + "]" * 51
    with pytest.raises(DepthRefused):
        parse_json(valid_over, expected=list, max_depth=50)
    with pytest.raises(DepthRefused):
        parse_stored_json(valid_over)


def test_valid_over_depth_with_unpaired_surrogate_is_depth_refused_in_both_orders() -> None:
    """Depth wins over deferred surrogate refusal in both sibling orders on both doors."""
    deep = "[" * 50 + "0" + "]" * 50
    for raw in (f'{{"s": "\\ud800", "d": {deep}}}', f'{{"d": {deep}, "s": "\\ud800"}}'):
        with pytest.raises(DepthRefused):
            parse_stored_json(raw)
        with pytest.raises(DepthRefused):
            parse_json(raw, expected=dict, max_depth=50)


def test_decode_first_refusals_win_over_depth_for_nonfinite_and_huge_int() -> None:
    """Over-depth non-finite and huge-int tokens fail in decode before depth checks."""
    with pytest.raises(ParseRefused, match="non-finite") as parse_nonfinite:
        parse_json("[[NaN]]", expected=list, max_depth=1)
    assert not isinstance(parse_nonfinite.value, DepthRefused)
    deep = "[" * 51
    close = "]" * 51
    with pytest.raises(ParseRefused, match="non-finite") as stored_nonfinite:
        parse_stored_json(deep + "Infinity" + close)
    assert not isinstance(stored_nonfinite.value, DepthRefused)
    hostile = deep + "9" * (sys.get_int_max_str_digits() + 1) + close
    with pytest.raises(ParseRefused, match="not valid JSON") as parse_huge:
        parse_json(hostile, expected=list, max_depth=50)
    assert not isinstance(parse_huge.value, DepthRefused)
    with pytest.raises(ValueError) as stored_huge:
        parse_stored_json(hostile)
    assert not isinstance(stored_huge.value, json.JSONDecodeError)


def test_wide_containers_decode_and_validate_iteratively() -> None:
    """Functional wide-array and wide-object rows exercise the lazy walk."""
    numeric = "[" + ",".join(["1"] * 20_000) + "]"
    assert parse_json(numeric, expected=list, max_depth=1) == [1] * 20_000
    assert parse_stored_json(numeric) == [1] * 20_000
    mixed = '{"a": ' + numeric + ', "s": "caf\u00e9"}'
    assert parse_json(mixed, expected=dict, max_depth=2) == {"a": [1] * 20_000, "s": "caf\u00e9"}
    wide_dict = "{" + ",".join(f'"k{i}":{i}' for i in range(2000)) + "}"
    stored_dict = parse_stored_json(wide_dict)
    assert isinstance(stored_dict, dict) and len(stored_dict) == 2000


def test_brackets_escapes_and_unicode_bracket_escapes_inside_strings_stay_quiet() -> None:
    """QUIET: decoded string contents never count toward depth."""
    quoted = r'{"s": "q\"[[[{{{}}}]]]"}'
    assert parse_json(quoted, expected=dict, max_depth=1) == {"s": 'q"[[[{{{}}}]]]'}
    escaped = r'{"s": "\u005b\u005b\u005b"}'
    assert parse_json(escaped, expected=dict, max_depth=1) == {"s": "[[["}
    stored = parse_stored_json(quoted)
    assert isinstance(stored, dict) and stored["s"] == 'q"[[[{{{}}}]]]'


def test_empty_containers_and_roundtrip_are_admitted() -> None:
    """QUIET: empty containers and a rendered value round-trip through both doors."""
    assert parse_json('{"a": {}, "b": []}', expected=dict, max_depth=2) == {"a": {}, "b": []}
    assert parse_stored_json("{}") == {}
    assert parse_stored_json("[]") == []
    value = {"list": [1, {"k": "v"}], "flag": None}
    rendered = dump_json(value)
    assert parse_json(rendered, expected=dict, max_depth=5) == value
    assert parse_stored_json(rendered) == value
