"""The extract JSON door refuses lone surrogates in text and escaped wire strings."""

from __future__ import annotations

import pytest

from crawlutron_extract.json_door import JsonRefused, parse_json


def test_a_literal_lone_surrogate_is_refused() -> None:
    """Kills an uncaught UnicodeEncodeError from the byte-cap UTF-8 encode."""
    with pytest.raises(JsonRefused, match="surrogate"):
        parse_json('{"a": "' + chr(0xD800) + '"}')


def test_an_escaped_lone_surrogate_is_refused() -> None:
    """Kills a parse that admits a decoded unencodable str from a wire escape."""
    with pytest.raises(JsonRefused, match="surrogate"):
        parse_json(r'{"a":"\ud800"}')


def test_an_escaped_valid_pair_is_accepted() -> None:
    """QUIET: a paired escape decodes to a real scalar and must stay admitted."""
    assert parse_json(r'{"a":"\ud83d\ude00"}') == {"a": "\U0001f600"}


def test_a_literal_emoji_is_accepted() -> None:
    """QUIET: an ordinary astral character encodes to UTF-8 and stays admitted."""
    assert parse_json('{"a":"\U0001f600"}') == {"a": "\U0001f600"}
