"""Terminator chars and separators inside URL values never leak a secret's tail (#2435).

Every row asserts the whole redacted string for both doors, so an early stop at a
terminator character or a swallowed separator fails by exact value.
"""

from __future__ import annotations

from typing import cast

import pytest

from safe_url.url_redaction import (
    _decode_percent_lenient,
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
)
from tests._probe_counters import ProbedText

_TERMINATORS = ('"', "'", "<", ">", "|", "`", "{", "}", "\\", "^")
_DOORS = (redact_urls_in_text, mask_urls_for_display)


@pytest.mark.parametrize("terminator", _TERMINATORS)
@pytest.mark.parametrize("door", _DOORS)
@pytest.mark.parametrize("scheme", ("https://h/p", "notaurl"))
def test_a_terminator_character_inside_a_secret_value_never_leaks_its_tail(
    terminator: str, door, scheme: str
) -> None:
    """Kills mutant: stopping a masked value at a terminator char leaves the tail as prose."""
    tail = f"ab{terminator}cd"
    text = f"see {scheme}?token={tail} now"
    expected = f"see {scheme}?token=[REDACTED] now"
    assert door(text, keep_fragment=True) == expected


@pytest.mark.parametrize("door", _DOORS)
def test_a_terminator_tail_between_pairs_stays_masked_and_quiet_pairs_survive(door) -> None:
    """The masked value swallows its terminator tail but stops at the pair separator."""
    text = "see notaurl?q=hello&token=ab'cd&page=2 now"
    assert door(text, keep_fragment=True) == "see notaurl?q=hello&token=[REDACTED]&page=2 now"


@pytest.mark.parametrize("door", _DOORS)
def test_a_terminator_at_end_of_input_is_masked_inside_the_value(door) -> None:
    """End-of-input after a terminator is still a value tail, never a dangling leak."""
    assert door("notaurl?token=ab'cd", keep_fragment=True) == "notaurl?token=[REDACTED]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('"https://h/p?token=s3cret", done', '"https://h/p?token=[REDACTED]", done'),
        ('{"error":"https://h/p?token=s3cret"}', '{"error":"https://h/p?token=[REDACTED]"}'),
        ('{"error":"notaurl?token=s3cret"}', '{"error":"notaurl?token=[REDACTED]"}'),
        ("notaurl?token=ab'cd, next", "notaurl?token=[REDACTED] next"),
    ],
)
@pytest.mark.parametrize("door", _DOORS)
def test_a_closing_quote_or_punctuation_after_a_secret_value_survives(door, text: str, expected: str) -> None:
    """Quiet mutant kill: preserving closing syntax must not re-expose the masked tail."""
    assert door(text, keep_fragment=True) == expected


@pytest.mark.parametrize(
    ("prefix", "expected_pair"),
    [
        ("%e2%82%actoken", "€token=[REDACTED]"),
        ("%f0%9f%92%a9token", "💩token=[REDACTED]"),
        ("%c2%41token", "%c2Atoken=[REDACTED]"),
        ("%catoken", "%catoken=[REDACTED]"),
        ("%e2%82token", "%e2%82token=[REDACTED]"),
        ("%41%zztoken", "A%zztoken=[REDACTED]"),
    ],
)
def test_nested_percent_utf8_runs_exact(prefix: str, expected_pair: str) -> None:
    """Every UTF-8 run branch of the lenient decoder yields one exact masked pair."""
    assert redact_url(f"https://e.test/p?q={prefix}%3Dabc") == (f"https://e.test/p?q={expected_pair}")


@pytest.mark.parametrize("value", ["%e2%82%ac", "%f0%9f%92%a9", "%c2%41", "%ca", "%e2%82", "%41%zz"])
@pytest.mark.parametrize("door", _DOORS)
@pytest.mark.parametrize("scheme", ("https://h/p", "notaurl"))
def test_utf8_percent_values_under_a_secret_name_mask_whole(door, scheme: str, value: str) -> None:
    """3/4-byte, invalid-start, truncated and non-hex percent values all mask whole."""
    assert door(f"{scheme}?token={value} now", keep_fragment=True) == (f"{scheme}?token=[REDACTED] now")


def test_a_nested_plus_sign_decodes_to_space_and_still_masks() -> None:
    """The nested decoder's plus branch cannot hide a secret pair's value."""
    assert redact_url("https://e.test/p?q=token%3Dabc+def") == ("https://e.test/p?q=token=[REDACTED]")


@pytest.mark.parametrize("tail", ['ab"};CANARY', '{"id":"ab"};CANARY'])
@pytest.mark.parametrize("door", _DOORS)
def test_closing_punctuation_tail_cannot_smuggle_a_secret_tail(door, tail: str) -> None:
    """Kills mutant: loose closing punctuation accepts a quote and leaks the tail."""
    assert door(f"notaurl?token={tail} now", keep_fragment=True) == "notaurl?token=[REDACTED] now"
    assert door(f"https://h/p?token={tail} now", keep_fragment=True) == ("https://h/p?token=[REDACTED] now")


@pytest.mark.parametrize("quote", ["'", '"'])
def test_an_html_attribute_quote_before_gt_closes_the_url_span(quote: str) -> None:
    """Kills mutant: a quote before '>' swallowing the markup tail into the masked value."""
    text = f"<a href={quote}https://e.test/x?token=TOK{quote}>l</a>"
    expected = f"<a href={quote}https://e.test/x?token=[REDACTED]{quote}>l</a>"
    assert redact_urls_in_text(text, keep_fragment=True) == expected
    assert mask_urls_for_display(text, keep_fragment=True) == expected


@pytest.mark.parametrize("door", _DOORS)
def test_a_closing_quote_at_end_or_before_space_stays(door) -> None:
    """Every terminator-closing branch preserves a real delimiter after the secret value."""
    assert door('"https://h/p?token=s3cret"', keep_fragment=True) == ('"https://h/p?token=[REDACTED]"')
    assert door("notaurl?token=ab' cd", keep_fragment=True) == "notaurl?token=[REDACTED]' cd"


@pytest.mark.parametrize("door", _DOORS)
def test_a_closing_bracket_then_space_or_letter_after_quote(door) -> None:
    """Kills mutant: accepting or rejecting the closing bracket must match terminal syntax."""
    assert door('{"error":"https://h/p?token=s3cret"} next', keep_fragment=True) == (
        '{"error":"https://h/p?token=[REDACTED]"} next'
    )
    assert door('notaurl?token=ab"}x', keep_fragment=True) == "notaurl?token=[REDACTED]"


@pytest.mark.parametrize("door", _DOORS)
def test_schemeless_protocol_relative_url_masks_userinfo_and_query(door) -> None:
    """Protocol-relative spans keep the schemeless form while masking both credentials."""
    assert door("visit //user:secret@host/p?token=CANARY now", keep_fragment=True) == (
        "visit //[REDACTED]@host/p?token=[REDACTED] now"
    )
    assert door("visit //host/p?token=CANARY now", keep_fragment=True) == (
        "visit //host/p?token=[REDACTED] now"
    )
    assert door("see https://a.test/x?q=https://b.test/?token=CANARY now", keep_fragment=True) == (
        "see https://a.test/x?q=https://b.test/?token=[REDACTED] now"
    )


@pytest.mark.parametrize("door", _DOORS)
def test_a_colon_separator_after_a_secret_url_is_preserved(door) -> None:
    """Kills mutant: the URL span eats the ': ' separator into the masked query value."""
    for scheme in ("https://h/p", "notaurl"):
        assert door(f"service unreachable at {scheme}?token=s3cret: detail", keep_fragment=True) == (
            f"service unreachable at {scheme}?token=[REDACTED]: detail"
        )


@pytest.mark.parametrize("door", _DOORS)
def test_a_colon_inside_a_secret_value_is_consumed_with_its_tail(door) -> None:
    """Adversarial crossing: colon followed by a value char is part of the secret, not a separator."""
    assert door("service unreachable at notaurl?token=ab:cd now", keep_fragment=True) == (
        "service unreachable at notaurl?token=[REDACTED] now"
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://e.test/p?q=%card_number%3Dabc",
            "https://e.test/p?q=%card_number=[REDACTED]",
        ),
        (
            "https://e.test/p?q=%25zzcard_number%3Dabc",
            "https://e.test/p?q=%zzcard_number=[REDACTED]",
        ),
        ("https://e.test/p?q=token%3Dabc", "https://e.test/p?q=token=[REDACTED]"),
    ],
)
def test_a_nested_malformed_percent_secret_pair_is_masked(url: str, expected: str) -> None:
    """Kills mutant: losing the raw malformed name while decoding a nested pair leaks its value."""
    assert redact_url(url) == expected
    assert "abc" not in redact_url(url)


def test_redact_url_directly_masks_a_closing_punctuation_secret_tail() -> None:
    """Kills mutant: `_redact_query` splitting a semicolon leaves a trailing value exposed."""
    assert redact_url('https://h/p?token={"id":"ab"};CANARY') == "https://h/p?token=[REDACTED]"


class _SharedProbedText(ProbedText):
    """ProbedText whose slices and partitions keep sharing one probe ledger."""

    def __new__(cls, value: str, probes: list[int] | None = None) -> _SharedProbedText:
        instance = cast("_SharedProbedText", super().__new__(cls, value))
        if probes is not None:
            instance.probes = probes
        return instance

    def __getitem__(self, index):
        found = super().__getitem__(index)
        if isinstance(index, slice) and isinstance(found, str):
            return _SharedProbedText(found, self.probes)
        return found

    def partition(self, separator: str):
        return tuple(
            _SharedProbedText(part, self.probes) if isinstance(part, str) else part
            for part in super().partition(separator)
        )


@pytest.mark.parametrize("unit", ["%", "%z", "%%", "%zz", "%25z", "%z%zz", "%z-quiet"])
def test_redact_url_percent_work_count_is_linear(unit: str) -> None:
    """Total characters read through redact_url stay linear and double-n ~2x."""
    name = unit * 24 + "token"

    def probes_for(multiplier: int) -> int:
        raw = name * multiplier
        probed = _SharedProbedText(f"https://[::1/p?{raw}=CANARY")
        assert redact_url(probed) == f"https://[::1/p?{raw}=[REDACTED]"
        return sum(probed.probes)

    single = probes_for(1)
    doubled = probes_for(2)
    assert doubled <= 3 * single + 64
    assert doubled <= 20 * len(name * 2) + 128


def test_redact_url_unparseable_and_separator_and_log_escape_rows() -> None:
    """Pin the no-scheme, query-separator, and log-escape branches exactly."""
    assert redact_url("notaurl?token=CANARY") == "<unparseable-url>"
    assert redact_url("https://e.test/p?a=1&token=CANARY") == "https://e.test/p?a=1&token=[REDACTED]"
    assert redact_urls_in_text("notaurl?token=x\ny") == "notaurl?token=[REDACTED]\\ny"
    assert redact_urls_in_text("notaurl?token=x\u2028y") == "notaurl?token=[REDACTED]\\u2028y"


def test_mask_path_on_unparseable_bracketed_netloc_masks_path_and_query() -> None:
    """The unparseable bracketed-netloc branch masks a path credential too."""
    assert redact_url("https://user:secret@[::1/path?token=CANARY", mask_path=True) == (
        "https://[REDACTED]@[::1/[REDACTED]"
    )
    assert redact_url("https://user:secret@[::1?token=CANARY") == ("https://[REDACTED]@[::1?token=[REDACTED]")
    assert redact_url("https://[::1#session=CANARY") == "https://[::1#session=[REDACTED]"


@pytest.mark.parametrize(
    "value",
    [
        "%ca" * 64,
        "%e2%82" * 48,
        "%zz" * 64,
        "%e2%82%ac" * 24,
        "%f0%9f%92%a9" * 16,
        "%41%zz" * 32,
    ],
)
def test_lenient_percent_decoding_access_count_is_linear(value: str) -> None:
    """Total characters read stay linear; old index+=1 rescans every truncated suffix."""
    single = ProbedText(value)
    first = _decode_percent_lenient(single, plus=True)
    doubled = ProbedText(value * 2)
    second = _decode_percent_lenient(doubled, plus=True)
    assert sum(doubled.probes) <= 3 * sum(single.probes) + 64
    assert sum(doubled.probes) <= 8 * len(doubled) + 64
    assert first and second


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("%e2%82%actoken", "€token"),
        ("%f0%9f%92%a9token", "💩token"),
        ("%c2%41token", "%c2Atoken"),
        ("%catoken", "%catoken"),
        ("%e2%82token", "%e2%82token"),
        ("%41%zztoken", "A%zztoken"),
        ("%ca" * 8, "%ca" * 8),
        ("%e2%82%zztoken", "%e2%82%zztoken"),
    ],
)
def test_lenient_percent_decoding_preserves_exact_literal_outputs(value: str, expected: str) -> None:
    """Kills mutants: a new single-pass decoder must keep malformed bytes byte-identical."""
    assert _decode_percent_lenient(value, plus=True) == expected


@pytest.mark.parametrize("door", _DOORS)
def test_semicolon_pairs_mask_a_secret_and_keep_quiet_pairs(door) -> None:
    """Semicolon is a query separator in free text too, not only inside a parsed URL."""
    assert door("notaurl?a=1;token=CANARY;page=2", keep_fragment=True) == (
        "notaurl?a=1;token=[REDACTED];page=2"
    )
    assert door("notaurl?a=1;page=2", keep_fragment=True) == "notaurl?a=1;page=2"


@pytest.mark.parametrize("door", _DOORS)
def test_a_quiet_url_fragment_is_preserved_and_a_secret_fragment_pair_is_masked(door) -> None:
    """Pinned fragment behavior: quiet fragment text stays, a secret-named fragment pair masks."""
    assert door("quiet https://h/p?q=hello#frag", keep_fragment=True) == ("quiet https://h/p?q=hello#frag")
    assert door("secret https://h/p#session=CANARY&view=map", keep_fragment=True) == (
        "secret https://h/p#session=[REDACTED]&view=map"
    )
