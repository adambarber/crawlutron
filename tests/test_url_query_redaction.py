"""#1989 + #2435: a stable quiet query survives byte for byte; ambiguous structure masks whole."""

from __future__ import annotations

import pytest

from safe_url.url_redaction import redact_url

STABLE_QUIET_QUERY = "q=a+b&flag&page=2"


def test_a_stable_quiet_query_comes_back_byte_identical():
    """Kills mutant: rewrapping or re-encoding a query that carries no secret."""
    url = f"https://e.test/p?{STABLE_QUIET_QUERY}"
    assert redact_url(url) == url
    for query in ("q=a+b", "flag", "q=hello&page=2", "page=%C3%A9%C3%A9a.b~c"):
        candidate = f"https://e.test/p?{query}"
        assert redact_url(candidate) == candidate, f"stable quiet query rewritten: {candidate}"


@pytest.mark.parametrize(
    "query",
    [
        "a=b%26c=d&q=a+b&flag&n=1%3B2",
        "a=b%26c=d",
        "page=a%26b",
        "p=a%3B",
        "p=%26",
        "v=%2526",
        "page=%C3%A9%C3%A9a.b~c%3B",
    ],
)
def test_a_decode_that_changes_pair_structure_fails_closed_whole(query: str):
    """Kills the structure-change guard: encoded separators return the whole component mask."""
    assert redact_url(f"https://e.test/p?{query}") == "https://e.test/p?[REDACTED]"


@pytest.mark.parametrize(
    "query",
    [
        "q=token%3Dabc%26x",
        "q=token%3Dabc",
        "q=token%3Dabc+def",
        "a=1%26token=abc",
        "a=1%3Btoken=abc",
        "a=1%26ke%79=abc",
        "q=a%3Dtoken%3DSECRETVAL",
        "x%3Btoken%3DSECRETVAL=1",
        "next=%253Ftoken%253DSECRETVAL",
        "a=1&amp;token&=SECRETVAL",
        "q=a=token=SECRETVAL",
    ],
)
def test_a_nested_or_decoded_secret_pair_fails_closed_whole(query: str):
    """Kills the nested-pair arm: the whole component masks, never a hidden decoded tail."""
    redacted = redact_url(f"https://e.test/p?{query}")
    assert "SECRETVAL" not in redacted and "abc" not in redacted
    assert redacted == "https://e.test/p?[REDACTED]"


def test_the_secret_name_encoding_survives_beside_its_mask():
    """Kills mutant: re-encoding the masked name, so the caller's own spelling changes."""
    assert redact_url("https://e.test/p?ke%79=abc") == "https://e.test/p?ke%79=[REDACTED]"
    assert redact_url("https://e.test/p?token=%e2%82%ac") == "https://e.test/p?token=[REDACTED]"


def test_a_stable_secret_query_is_idempotent():
    """Kills mutant: a second pass changes a masked component."""
    once = redact_url("https://e.test/p?a=1&token=abc&page=2")
    assert once == "https://e.test/p?a=1&token=[REDACTED]&page=2"
    assert redact_url(once) == once
