"""#1989: a query's own encoding survives redaction, and only a secret value changes.

A caller's percent-encoding is part of the string it handed in: masking a neighbouring
parameter must never decode, re-encode or re-split a value that holds no secret.
"""

from __future__ import annotations

from urllib.parse import quote

import pytest

from safe_url import url_redaction
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import (
    is_secret_name,
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
)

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


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("q=%25253Ftoken%25253Dabc", "https://e.test/p?q=?token=[REDACTED]"),
        ("q=%25253F%252574oken%25253Dabc", "https://e.test/p?q=?token=[REDACTED]"),
    ],
)
def test_a_triple_encoded_nested_secret_pair_is_still_masked(query, expected):
    """Kills mutant: a strict two-pass cap that leaves a triple-encoded secret pair raw."""
    assert redact_url(f"https://e.test/p?{query}") == expected


def test_an_over_cap_encoded_secret_pair_fails_closed_instead_of_leaking():
    """Kills mutant: a bounded decode cap that returns over-cap encoded text raw."""
    redacted = redact_url("https://e.test/p?q=%2525253Ftoken%2525253Dabc")
    assert redacted == "https://e.test/p?q=[REDACTED]"
    assert "abc" not in redacted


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


def test_a_long_matrix_path_scans_linearly_and_masks_only_the_secret_pair():
    """Equality row: long matrix paths keep only the secret pair masked; op-count row beside it."""
    prefix = "https://e.test/" + ";mode=grid" * 2_000
    assert redact_url(f"{prefix};token=abc") == f"{prefix};token=[REDACTED]"
    encoded = "https://e.test/" + "p%3Bmode%3Dgrid" * 2_000 + "%3Btoken%3Dabc"
    assert redact_url(encoded) == "https://e.test/[REDACTED]"


def test_a_long_matrix_path_pair_checks_scale_linearly(monkeypatch):
    """Deterministic operation count: a pure per-pair rescan blows the linear bound."""
    calls = 0
    real = url_redaction.is_secret_name

    def counting(name: str, *, sink: NameSink = NameSink.LOG) -> bool:
        nonlocal calls
        calls += 1
        return real(name, sink=sink)

    monkeypatch.setattr(url_redaction, "is_secret_name", counting)

    def checks_for(pairs: int) -> int:
        nonlocal calls
        calls = 0
        url = "https://e.test/" + ";mode=grid" * pairs
        assert redact_url(url) == url
        return calls

    small = checks_for(200)
    large = checks_for(400)
    assert large <= 3 * small
    assert large - small <= 2 * (400 - 200) + 10


def test_a_plain_query_value_skips_the_nested_pair_detector(monkeypatch):
    """Public-door seam kills dropping the short-circuit so plain values decode."""
    seen: list[str] = []

    def detector(value: str, *, sink: NameSink, depth: int) -> bool:
        seen.append(value)
        return False

    monkeypatch.setattr(url_redaction, "_carries_a_nested_secret_pair", detector)
    assert redact_url("https://e.test/p?q=plain-value") == "https://e.test/p?q=plain-value"
    assert seen == []
    for marker in "% = ?".split():
        seen.clear()
        url = f"https://e.test/p?q=x{marker}y"
        assert redact_url(url) == url
        assert seen == [f"x{marker}y"], marker


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("token=abc", "https://e.test/p?token=[REDACTED]"),
        ("%74oken=abc", "https://e.test/p?%74oken=[REDACTED]"),
        ("%2574oken=abc", "https://e.test/p?%2574oken=[REDACTED]"),
        ("%252574oken=abc", "https://e.test/p?%252574oken=[REDACTED]"),
        ("x%3Ftoken%3Dabc=1", "https://e.test/p?[REDACTED]"),
        ("x%3F%2574oken%3Dabc=1", "https://e.test/p?[REDACTED]"),
        ("x%3F%252574oken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ],
)
@pytest.mark.parametrize("sink", [NameSink.LOG, NameSink.CALLER_VISIBLE], ids=["log", "caller"])
def test_secret_names_and_name_embedded_pairs_mask_whole_or_value(query, expected, sink):
    """Kills mutant: preserving a raw name that itself embeds a secret pair."""
    redacted = redact_url(f"https://e.test/p?{query}", sink=sink)
    assert redacted == expected
    assert "abc" not in redacted


@pytest.mark.parametrize(
    "query",
    [
        "x%3Fmode%3Dgrid=1",
        "x%253Fmode%253Dgrid=1",
        "x%3Ffoo%3Dbar=1",
        "x%253Ffoo%253Dbar=1",
    ],
)
def test_ordinary_encoded_pairs_inside_query_names_stay_byte_identical(query):
    """Quiet row: a non-secret pair hidden in a query name is not over-masked."""
    url = f"https://e.test/p?{query}"
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        assert redact_url(url, sink=sink) == url, (query, sink)


def test_name_embedded_and_value_embedded_pairs_fail_closed_differently():
    """Name-embedded pairs drop the chunk; value-embedded keep the outer name."""
    assert redact_url("https://e.test/p?x%3Ftoken%3Dabc=1") == "https://e.test/p?[REDACTED]"
    assert redact_url("https://e.test/p?q=x%3Ftoken%3Dabc") == "https://e.test/p?q=x?token=[REDACTED]"


def _deep_pair_encoding(layers: int) -> str:
    """The ``?token=abc`` pair percent-encoded ``layers`` times."""
    encoded = "?token=abc"
    for _ in range(layers):
        encoded = quote(encoded, safe="")
    return encoded


@pytest.mark.parametrize("layers", [17, 18, 19, 20])
def test_nesting_past_the_detection_cap_fails_closed_at_every_door(layers):
    """Kills mutants: over-cap raw return, unstable decode accept, unpaired over-cap leak."""
    encoded = _deep_pair_encoding(layers)
    assert redact_url(f"https://e.test/p?q={encoded}") == "https://e.test/p?q=[REDACTED]"
    assert redact_url(f"https://e.test/p#{encoded}", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    assert redact_url(f"https://e.test/p?{encoded}") == "https://e.test/p?[REDACTED]"
    assert url_redaction._masked_pair_token(encoded, sink=NameSink.LOG, depth=3) == "[REDACTED]"
    assert redact_urls_in_text(f"logged /p{encoded} here") == "logged [REDACTED] here"
    assert mask_urls_for_display(f"logged /p{encoded} here") == "logged [REDACTED] here"


def test_mask_path_on_an_unparseable_url_still_masks_the_path():
    """Kills mutant: the unparseable fallback ignoring ``mask_path``."""
    assert redact_url("https://[bad/p", mask_path=True) == "https://[bad/[REDACTED]"


@pytest.mark.parametrize(
    ("url", "keep_fragment", "expected"),
    [
        ("https://e.test/p%3Btoken%3Dabc ok", False, "https://e.test/[REDACTED] ok"),
        ("https://e.test/p#x%3Btoken%3Dabc ok", True, "https://e.test/p#[REDACTED] ok"),
    ],
)
def test_a_whitespace_fail_closed_token_keeps_its_structural_prefix(url, keep_fragment, expected):
    """Kills mutant: slicing a leading marker that fail-closed replacement dropped."""
    assert redact_url(url, keep_fragment=keep_fragment) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://[bad/p%3Btoken%3Dabc",
        "https://[bad/p%3Ftoken%3Dabc",
        "https://[bad/p%253Btoken%253Dabc",
        "https://[bad/p%3B%2574oken%3Dabc",
    ],
)
def test_an_unparseable_url_masks_encoded_secret_pairs(url):
    """Kills mutant: raw-only pair scan in the unparseable fallback leaking encoded pairs."""
    assert redact_url(url) == "https://[bad/[REDACTED]"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://[bad?token=abc", "https://[bad?token=[REDACTED]"),
        ("https://[bad;token=abc", "https://[bad;token=[REDACTED]"),
        ("https://[bad?token=abc/p", "https://[bad?token=[REDACTED]/p"),
        ("https://[bad;token=abc/p", "https://[bad;token=[REDACTED]/p"),
        ("https://[bad%3Ftoken%3Dabc/p", "https://[REDACTED]/p"),
        ("https://[bad%3Btoken%3Dabc/p", "https://[REDACTED]/p"),
        ("https://[bad%253Ftoken%253Dabc/p", "https://[REDACTED]/p"),
        ("https://[bad%25253Ftoken%25253Dabc/p", "https://[REDACTED]/p"),
        ("https://[bad%253F%252574oken%253Dabc/p", "https://[REDACTED]/p"),
        ("https://u:pw@[bad?token=abc", "https://[REDACTED]@[bad?token=[REDACTED]"),
        ("https://u:pw@[bad%3Ftoken%3Dabc/p", "https://[REDACTED]/p"),
    ],
)
def test_an_unparseable_authority_masks_literal_and_encoded_secret_pairs(url, expected):
    """Kills mutant: scanning only the path remainder in the unparseable fallback."""
    redacted = redact_url(url)
    assert redacted == expected
    assert "abc" not in redacted


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://ex\uff0fample.com/p?token=abc", "https://ex\uff0fample.com/p?token=[REDACTED]"),
        ("https://ex\uff0f?token=abc", "https://ex\uff0f?token=[REDACTED]"),
        ("https://[bad;mode=grid/p", "https://[bad;mode=grid/p"),
        ("https://[bad?mode=grid/p", "https://[bad?mode=grid/p"),
    ],
)
def test_an_nfkc_invalid_or_quiet_unparseable_authority_masks_only_its_secret(url, expected):
    """Quiet rows: kills refusing/masking quiet malformed authorities or leaking NFKC secrets."""
    assert redact_url(url) == expected


@pytest.mark.parametrize(
    "fragment",
    [
        "x%3Btoken%3Dabc",
        "x%3Ftoken%3Dabc",
        "x%253Btoken%253Dabc",
        "x%3B%2574oken%3Dabc",
    ],
)
def test_a_kept_fragment_masks_encoded_secret_pairs(fragment):
    """Kills mutant: scanning kept fragments without the decoded fail-closed layer."""
    assert redact_url(f"https://e.test/p#{fragment}", keep_fragment=True) == "https://e.test/p#[REDACTED]"


def test_a_kept_fragment_masks_semicolon_and_double_encoded_secret_pairs():
    """Kills mutant: dropping ``;`` or the decode cap from the fragment pair scan."""
    assert redact_url("https://e.test/p#a=1;token=abc", keep_fragment=True) == (
        "https://e.test/p#a=1;token=[REDACTED]"
    )
    assert redact_url("https://e.test/p#%256Bey=abc", keep_fragment=True) == (
        "https://e.test/p#%256Bey=[REDACTED]"
    )


def test_a_caller_visible_encoded_secret_pair_in_a_kept_fragment_is_masked():
    """Kills mutant: sending display fragments around the fail-closed pair scan."""
    assert mask_urls_for_display("https://e.test/p#x%3Btoken%3Dabc", keep_fragment=True) == (
        "https://e.test/p#[REDACTED]"
    )


def test_encoded_non_secret_paths_fragments_and_queries_stay_byte_identical():
    """Quiet rows: kills over-masking of encoded non-secret pairs in every URL layer."""
    for url in (
        "https://e.test/p%3Bmode%3Dgrid",
        "https://e.test/p%C3%A9%C3%A9a.b~c%3B",
        "https://e.test/p?q=%253Ffoo%253Dbar",
        "https://e.test/p?q=%25253Ffoo%25253Dbar",
    ):
        assert redact_url(url) == url, url
    fragment = "https://e.test/p#x%3Bmode%3Dgrid"
    assert redact_url(fragment, keep_fragment=True) == fragment


def test_a_caller_visible_nested_secret_name_is_masked():
    """Kills mutant: segmenting a decoded name without splitting leading URL punctuation."""
    assert is_secret_name("?token", sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name("?zipcode", sink=NameSink.CALLER_VISIBLE) is False
    url = "https://e.test/p?q=%3Ftoken%3Dabc"
    expected = "https://e.test/p?q=?token=[REDACTED]"
    assert redact_url(url, sink=NameSink.CALLER_VISIBLE) == expected
    assert mask_urls_for_display(url) == expected
