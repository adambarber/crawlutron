"""Deterministic work-shape rows for the text and URL doors (#2386, #2435)."""

from __future__ import annotations

import pytest

from safe_url.text_delimiters import DELIMITERS, QuoteMode
from safe_url.text_spans import parse_assignment_key
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._probe_counters import assert_linear_work, trace_work

_TEXT_DOORS = (redact_urls_in_text, mask_urls_for_display)


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
def test_multi_token_concat_work_is_linear(door) -> None:
    """Kills mutant: a per-token full-line rescan, quadratic in concatenated tokens."""
    base = "https://e.test/p?q=hello "
    single_text = base * 40
    doubled_text = base * 80
    with trace_work() as ledger:
        single_out = door(single_text)
    single = ledger.events
    with trace_work() as ledger:
        doubled_out = door(doubled_text)
    doubled = ledger.events
    assert single_out == single_text
    assert doubled_out == doubled_text
    assert_linear_work(single, doubled, len(doubled_text))


def test_many_pair_query_work_is_linear() -> None:
    """Kills mutant: reparsing or rescanning every prior pair per field."""
    single = "https://e.test/p?" + "&".join(f"a{i}=b" for i in range(60))
    doubled = "https://e.test/p?" + "&".join(f"a{i}=b" for i in range(120))
    with trace_work() as ledger:
        assert redact_url(single) == single
    single_events = ledger.events
    with trace_work() as ledger:
        assert redact_url(doubled) == doubled
    doubled_events = ledger.events
    assert_linear_work(single_events, doubled_events, len(doubled))


def _assert_repeat_linear(door, token: str, expected: str, reps: int, label: str = "") -> None:
    single_text = token * reps
    doubled_text = token * (reps * 2)
    with trace_work() as ledger:
        single_out = door(single_text)
    single_events = ledger.events
    with trace_work() as ledger:
        doubled_out = door(doubled_text)
    doubled_events = ledger.events
    assert single_out == expected * reps, label
    assert doubled_out == expected * (reps * 2), label
    assert_linear_work(single_events, doubled_events, len(doubled_text))


_CREDENTIAL_SPAN_ROWS = (
    ("dense-userinfo", "user:secret@host ", "[REDACTED] ", 30),
    ("dense-split-userinfo", "user:secret @host ", "[REDACTED]@host ", 30),
    ("dense-open-pair", "?token= SECRET ", "[REDACTED] ", 30),
    ("nbsp-value", "token = \u00a0 SECRET ", "[REDACTED] ", 30),
    ("operator-chain", "token = = SECRET ", "[REDACTED] ", 30),
    ("mixed-gap", "token \u00a0= SECRET ", "[REDACTED] ", 30),
    ("wrapper-span", 'token = "VALUE ONE" ', "[REDACTED] ", 30),
    ("colon", 'token: "VALUE ONE" ', "[REDACTED] ", 20),
    ("json", '{"token":"VALUE ONE"} ', "[REDACTED] ", 20),
)


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
@pytest.mark.parametrize(
    ("label", "token", "expected", "reps"),
    _CREDENTIAL_SPAN_ROWS,
    ids=[row[0] for row in _CREDENTIAL_SPAN_ROWS],
)
def test_repeat_span_work_is_linear(door, label: str, token: str, expected: str, reps: int) -> None:
    """Kills M15/M16/N5/N6/N11/N23 and W-colon-json-rescan work mutants."""
    _assert_repeat_linear(door, token, expected, reps, label)


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
def test_delimiter_wrapper_work_is_linear(door) -> None:
    """Kills W-delim-rescan mutant: rescanning earlier segments per delimiter wrapper token."""
    _assert_repeat_linear(door, 'token = ("VALUE ONE") ', "[REDACTED] ", 20)


def _assert_depth_linear(transform, low_input: str, high_input: str, expected: list[str]) -> None:
    with trace_work() as ledger:
        low_out = transform(low_input)
    low_events = ledger.events
    with trace_work() as ledger:
        high_out = transform(high_input)
    high_events = ledger.events
    assert [low_out, high_out] == expected
    assert_linear_work(low_events, high_events, len(high_input))


_DEPTHS_20_160 = pytest.mark.parametrize(
    ("low", "high"), [(20, 40), (40, 80), (80, 160)], ids=["20-40", "40-80", "80-160"]
)


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
@_DEPTHS_20_160
def test_deep_nested_wrapper_work_is_linear(door, low: int, high: int) -> None:
    """Kills M-F2-stack/M-F2-peel: immutable stack copies or wrapper peeling rescans."""

    def nested(depth: int) -> str:
        return "(" * depth + "token=SECRET" + ")" * depth

    _assert_depth_linear(door, nested(low), nested(high), ["[REDACTED]", "[REDACTED]"])


_STACK_WRAPPERS = tuple(row for row in DELIMITERS if row.quote_mode is QuoteMode.STACK)


def _mixed_wrappers(depth: int) -> str:
    opens = "".join(_STACK_WRAPPERS[index % len(_STACK_WRAPPERS)].opener for index in range(depth))
    closes = "".join(_STACK_WRAPPERS[index % len(_STACK_WRAPPERS)].closer for index in reversed(range(depth)))
    return opens + "token=SECRET" + closes


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
def test_mixed_wrapper_roster_work_is_linear(door) -> None:
    """Kills M-F2-stack/M-F2-index: mixed STACK kinds growing quadratically."""
    _assert_depth_linear(door, _mixed_wrappers(10), _mixed_wrappers(20), ["[REDACTED]", "[REDACTED]"])


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
def test_deep_wrapped_assignment_work_is_linear(door) -> None:
    """Kills M-F2-stack/M-F2-peel on split open-pair wrapper value consumption."""
    low = "token = " + "(" * 20 + "VALUE ONE" + ")" * 20
    high = "token = " + "(" * 40 + "VALUE ONE" + ")" * 40
    _assert_depth_linear(door, low, high, ["[REDACTED]", "[REDACTED]"])


_QUERY_SHAPES = (
    ("query", lambda depth: "https://e.test/p?q=" + "(" * depth + "token" + ")" * depth + ":SECRET"),
    (
        "query-encoded",
        lambda depth: "https://e.test/p?q=" + "(" * depth + "token" + ")" * depth + "%3ASECRET",
    ),
    ("path", lambda depth: "https://e.test/" + "(" * depth + "token" + ")" * depth + ":SECRET"),
    (
        "path-encoded",
        lambda depth: "https://e.test/" + "(" * depth + "token" + ")" * depth + "%3ASECRET",
    ),
    ("query-wrapped", lambda depth: "https://e.test/p?q=" + "(" * depth + "token:SECRET" + ")" * depth),
    (
        "query-wrapped-encoded",
        lambda depth: "https://e.test/p?q=" + "(" * depth + "token%3ASECRET" + ")" * depth,
    ),
    ("path-wrapped", lambda depth: "https://e.test/" + "(" * depth + "token:SECRET" + ")" * depth),
)


_DEPTHS_10_40 = pytest.mark.parametrize(("low", "high"), [(10, 20), (20, 40)], ids=["10-20", "20-40"])


@pytest.mark.parametrize(("label", "make"), _QUERY_SHAPES, ids=[row[0] for row in _QUERY_SHAPES])
@_DEPTHS_10_40
@pytest.mark.parametrize("door_kind", ["text-log", "text-display", "url"])
def test_deep_nested_url_component_work_is_linear(
    label: str, make, low: int, high: int, door_kind: str
) -> None:
    """Kills M-F2-index/M-F2-shared on deep wrapped URL components and encoded variants."""
    if door_kind == "url":

        def transform(value: str) -> str:
            return redact_url(value, keep_fragment=True)

        expected_url = (
            "https://e.test/[REDACTED]" if label.startswith("path") else "https://e.test/p?[REDACTED]"
        )
        _assert_depth_linear(transform, make(low), make(high), [expected_url, expected_url])
        return
    if door_kind == "text-log":

        def transform(value: str) -> str:
            return redact_urls_in_text(value, keep_fragment=True, escape_controls=False)
    else:

        def transform(value: str) -> str:
            return mask_urls_for_display(value, keep_fragment=True)

    _assert_depth_linear(transform, make(low), make(high), ["[REDACTED]", "[REDACTED]"])


@_DEPTHS_10_40
def test_authority_trouble_work_is_linear(low: int, high: int) -> None:
    """Kills M-F2-stack/M-F2-index on one authority trouble scan."""

    def transform(value: str) -> str:
        return redact_url(value)

    def authority(depth: int) -> str:
        return "https://host;" + "(" * depth + "token" + ")" * depth + "=SECRET"

    _assert_depth_linear(transform, authority(low), authority(high), ["https://[REDACTED]"] * 2)


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
@_DEPTHS_20_160
def test_quote_stack_and_unmatched_wrapper_work_is_linear(door, low: int, high: int) -> None:
    """Quote+stack and unmatched depth stay linear across three depth pairs."""
    quote_stack_low = '"' + "(" * low + "token:SECRET" + ")" * low + '"'
    quote_stack_high = '"' + "(" * high + "token:SECRET" + ")" * high + '"'
    _assert_depth_linear(door, quote_stack_low, quote_stack_high, ["[REDACTED]", "[REDACTED]"])
    unmatched_low = "(" * low + "token:SECRET" + ")" * low + '"'
    unmatched_high = "(" * high + "token:SECRET" + ")" * high + '"'
    _assert_depth_linear(door, unmatched_low, unmatched_high, ["[REDACTED]", "[REDACTED]"])


@pytest.mark.parametrize("door", _TEXT_DOORS, ids=["log-text", "display-text"])
@_DEPTHS_20_160
def test_mixed_quote_stack_unmatched_work_is_linear(door, low: int, high: int) -> None:
    """Kills M-FC-complete-flag: unclosed quote plus open stack depth stays linear."""
    mixed_low = '"' * low + "(" * low + "token:SECRET"
    mixed_high = '"' * high + "(" * high + "token:SECRET"
    _assert_depth_linear(door, mixed_low, mixed_high, ["[REDACTED]", "[REDACTED]"])


@_DEPTHS_10_40
def test_separator_run_work_through_parse_assignment_key_is_linear(low: int, high: int) -> None:
    """Kills M-F2-shared/M-F2-index: runs rescanned per candidate or copied per wrapper."""

    def transform(value: str) -> str:
        return parse_assignment_key(value).name

    def separators(depth: int) -> str:
        return "(" * depth + "a=b" * depth + ")" * depth

    _assert_depth_linear(transform, separators(low), separators(high), ["a", "a"])
