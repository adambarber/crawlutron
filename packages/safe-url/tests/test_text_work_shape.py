"""Deterministic work-shape rows for the text and URL doors (#2386, #2435)."""

from __future__ import annotations

import pytest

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
