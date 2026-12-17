"""#1989: a query's own encoding survives redaction, and only a secret value changes.

A caller's percent-encoding is part of the string it handed in: masking a neighbouring
parameter must never decode, re-encode or re-split a value that holds no secret.
"""

from __future__ import annotations

import pytest

from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import is_secret_name, mask_urls_for_display, redact_url

AN_ENCODED_QUERY_WITHOUT_A_SECRET = "https://e.test/p?a=b%26c=d&q=a+b&flag&n=1%3B2"


def test_a_query_with_no_secret_pair_comes_back_byte_identical():
    """Kills mutant: splitting the decoded value on its separators, then re-encoding both halves.

    The pre-#1989 door bought ``?a=b%26c=d`` as ``?a=b=&c=d``: one pair became two, the
    first of them valueless, and ``+`` and ``;`` were rewritten on a query with no secret.
    """
    assert redact_url(AN_ENCODED_QUERY_WITHOUT_A_SECRET) == AN_ENCODED_QUERY_WITHOUT_A_SECRET
    for query in ("a=b%26c=d", "q=a+b", "flag", "n=1%3B2", "v=%2526"):
        url = f"https://e.test/p?{query}"
        assert redact_url(url) == url, f"a valueless-of-secret query was rewritten: {url}"


def test_a_nested_secret_pair_inside_one_encoded_value_is_still_masked():
    """Kills mutant: dropping the nested-value recursion, which leaves ``q``'s token pair raw.

    ``?q=token%3Dabc%26x`` decodes to a value carrying a whole secret pair; masking nothing
    there would hand the token back to the log in plain sight.
    """
    redacted = redact_url("https://e.test/p?q=token%3Dabc%26x")
    assert "abc" not in redacted, redacted
    assert redacted == "https://e.test/p?q=token=[REDACTED]&x", redacted


@pytest.mark.parametrize(
    "query",
    ["a=1%26token=abc", "a=1%3Btoken=abc", "a=1%26ke%79=abc"],
)
def test_a_nested_secret_pair_behind_another_parameter_is_masked(query):
    """Kills mutant: masking a nested pair only when it is the value's FIRST pair."""
    redacted = redact_url(f"https://e.test/p?{query}")
    assert "abc" not in redacted, redacted


def test_a_nested_pair_with_no_secret_name_keeps_its_encoding():
    """Kills the over-masking mutant: rewriting a nested value whose names are all ordinary."""
    url = "https://e.test/p?a=b%26c=d"
    assert redact_url(url) == url, "an ordinary nested value was decoded or re-encoded"


def test_the_secret_name_encoding_survives_beside_its_mask():
    """Kills mutant: re-encoding the masked name, so the caller's own spelling changes."""
    assert redact_url("https://e.test/p?ke%79=abc") == "https://e.test/p?ke%79=[REDACTED]"


def test_a_secret_pair_encoded_without_a_separator_is_still_masked():
    """Kills mutant: gating the nested walk on a raw separator, which leaves ``token=abc`` verbatim.

    ``?q=token%3Dabc`` decodes to one whole secret pair with no separator anywhere, so a gate
    that asks "does this value hold a raw ``&``/``;``" never walks it and hands over the secret.
    """
    redacted = redact_url("https://e.test/p?q=token%3Dabc")
    assert "abc" not in redacted, redacted
    assert redacted == "https://e.test/p?q=token=[REDACTED]", redacted


@pytest.mark.parametrize("query", ["page=%C3%A9%C3%A9a.b~c%3B", "page=a%26b", "p=a%3B", "p=%26"])
def test_a_decoded_separator_without_a_pair_is_not_a_pair_list(query):
    """Kills mutant: equating "has a decoded separator" with "is a pair list".

    A lone ``;``/``&`` in an ordinary value is that value's own punctuation, not a boundary
    between two parameters, so the pair must come back exactly as the caller wrote it.
    """
    url = f"https://e.test/p?{query}"
    assert redact_url(url) == url, f"an ordinary value was re-split or re-encoded: {url}"


@pytest.mark.parametrize(
    "query",
    ["q=%253Ftoken%253Dabc", "q=%2526token%253Dabc"],
)
def test_a_double_encoded_nested_secret_pair_is_still_masked(query):
    """Kills mutant: dropping the bounded second decode, which leaves ``%253Ftoken%253Dabc`` raw."""
    redacted = redact_url(f"https://e.test/p?{query}")
    assert "abc" not in redacted, redacted
    assert "[REDACTED]" in redacted, redacted


def test_an_encoded_pair_chunk_without_a_literal_equals_is_decoded_and_masked():
    """Kills mutant: gating nested decode on a literal ``=`` in the raw chunk."""
    assert redact_url("https://e.test/p?%3Ftoken%3Dabc") == "https://e.test/p??token=[REDACTED]"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/p?%2574oken=abc", "https://e.test/p?%2574oken=[REDACTED]"),
        ("https://e.test/p?ke%2579=abc", "https://e.test/p?ke%2579=[REDACTED]"),
    ],
)
def test_a_double_encoded_query_name_is_still_masked(url, expected):
    """Kills mutant: decoding a query pair's name only once, which leaks ``%2574oken``."""
    assert redact_url(url) == expected


def test_the_bounded_decode_cap_leaves_a_triple_encoded_pair_untouched():
    """Kills mutant: an unbounded decode loop, which would reach a third layer."""
    url = "https://e.test/p?q=%25253Ftoken%25253Dabc"
    assert redact_url(url) == url


@pytest.mark.parametrize("query", ["q=a%3D1%3Ftoken%3Dabc", "q=a%3D1%23token%3Dabc"])
def test_a_nested_secret_pair_after_a_nested_equals_is_masked(query):
    """Kills mutant: not splitting a decoded value on its nested ``?``/``#`` boundaries."""
    redacted = redact_url(f"https://e.test/p?{query}")
    assert "abc" not in redacted and "[REDACTED]" in redacted, redacted


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/p/x;token=abc", "https://e.test/p/x;token=[REDACTED]"),
        ("https://e.test/p/x;ke%79=abc", "https://e.test/p/x;ke%79=[REDACTED]"),
        (
            "https://e.test/p;token=abc;mode=grid",
            "https://e.test/p;token=[REDACTED];mode=grid",
        ),
    ],
)
def test_a_path_matrix_param_is_masked_and_stops_at_the_next_semicolon(url, expected):
    """Kills mutant: omitting ``;`` from the pair markers or the value terminators."""
    assert redact_url(url) == expected


def test_an_ordinary_path_matrix_parameter_survives_byte_for_byte():
    """Kills the over-masking mutant: masking a whole path or an ordinary semicolon pair."""
    url = "https://e.test/p;mode=grid;page=2"
    assert redact_url(url) == url


def test_an_encoded_path_separator_carrying_a_secret_masks_the_path_whole():
    """Kills mutant: leaving an encoded matrix separator unscanned (fail-closed path mask)."""
    redacted = redact_url("https://e.test/p%3Btoken%3Dabc")
    assert redacted == "https://e.test/[REDACTED]"
    assert "token" not in redacted and "abc" not in redacted


def test_a_kept_fragment_masks_semicolon_and_double_encoded_secret_pairs():
    """Kills mutant: dropping ``;`` or the decode cap from the fragment pair scan."""
    assert redact_url("https://e.test/p#a=1;token=abc", keep_fragment=True) == (
        "https://e.test/p#a=1;token=[REDACTED]"
    )
    assert redact_url("https://e.test/p#%256Bey=abc", keep_fragment=True) == (
        "https://e.test/p#%256Bey=[REDACTED]"
    )


def test_a_caller_visible_nested_secret_name_is_masked():
    """Kills mutant: segmenting a decoded name without splitting leading URL punctuation."""
    assert is_secret_name("?token", sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name("?zipcode", sink=NameSink.CALLER_VISIBLE) is False
    url = "https://e.test/p?q=%3Ftoken%3Dabc"
    expected = "https://e.test/p?q=?token=[REDACTED]"
    assert redact_url(url, sink=NameSink.CALLER_VISIBLE) == expected
    assert mask_urls_for_display(url) == expected
