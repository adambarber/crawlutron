"""The JSON parse doors refuse unpaired surrogates in text and escaped wire strings."""

from __future__ import annotations

import pytest

from crawlutron.safety.json_safe import ParseRefused, parse_json, parse_stored_json


def test_a_lone_surrogate_in_the_input_text_is_refused() -> None:
    """Kills an uncaught UnicodeEncodeError from the byte-cap UTF-8 encode."""
    with pytest.raises(ParseRefused, match="surrogate"):
        parse_json('{"a": "' + chr(0xD800) + '"}', expected=dict, max_depth=5)


def test_an_escaped_unpaired_surrogate_in_a_wire_string_is_refused() -> None:
    """Kills a parse that admits a decoded unencodable str from the wire escape."""
    with pytest.raises(ParseRefused, match="surrogate"):
        parse_json(r'{"a":"\ud800"}', expected=dict, max_depth=5)


def test_a_valid_surrogate_pair_in_a_wire_string_is_accepted() -> None:
    """QUIET: a paired escape decodes to a real scalar and must stay admitted."""
    assert parse_json(r'{"a":"\ud83d\ude00"}', expected=dict, max_depth=5) == {"a": "\U0001f600"}


def test_a_nested_lone_surrogate_is_refused() -> None:
    """The guard walks containers: a surrogate inside a list is refused too."""
    with pytest.raises(ParseRefused, match="surrogate"):
        parse_json('["' + chr(0xDC00) + '"]', expected=list, max_depth=5)


def test_the_stored_json_door_refuses_an_escaped_unpaired_surrogate() -> None:
    """The stored column door shares the decoded-text refusal."""
    with pytest.raises(ParseRefused, match="surrogate"):
        parse_stored_json(r'{"a":"\ud800"}')


def test_an_escaped_lone_surrogate_list_element_is_refused() -> None:
    """Pins the list arm: the text is encodable, so only the container walk can refuse."""
    with pytest.raises(ParseRefused, match="surrogate"):
        parse_json(r'{"a":["\ud800"]}', expected=dict, max_depth=5)


def test_an_escaped_lone_surrogate_dict_key_is_refused() -> None:
    """Pins the dict-key arm: a key decodes to the same unencodable str as a value."""
    with pytest.raises(ParseRefused, match="surrogate"):
        parse_json(r'{"\ud800":1}', expected=dict, max_depth=5)
