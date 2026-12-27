"""One name predicate, typed finding door and deterministic work counts (#2386, #2435)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from safe_url.secret_name_opinion import SECRET_NAME_ROSTER, NameSink
from safe_url.secret_name_opinion import is_secret_name as opinion_is_secret_name
from safe_url.url_redaction import (
    is_secret_name,
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
)

_TEXT_DOORS = (redact_urls_in_text, mask_urls_for_display)


# ---------------------------------------------------------------- name predicate matrix

_ROSTER_SAMPLE = (
    "token",
    "password",
    "secret",
    "api_key",
    "access_token",
    "card_number",
    "hmac",
    "mfa",
    "pin",
)


@pytest.mark.parametrize("name", _ROSTER_SAMPLE)
@pytest.mark.parametrize(
    "template",
    [
        "{name}",
        "{name}%zz",
        "{name}%",
        "%{name}",
        "%z{name}",
        "to%{name}",
        "{name}%z",
        "%25{name}",
        "%2{name}",
        "{name}%41",
        "{name}&#x41;",
    ],
)
def test_any_percent_or_entity_form_of_a_roster_name_is_secret(name: str, template: str) -> None:
    """Kills mutant: narrowing ambiguity to validated percent triplets or a spelling list."""
    raw = template.format(name=name)
    assert opinion_is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is True
    assert opinion_is_secret_name(raw, sink=NameSink.LOG) is True
    assert is_secret_name(raw) is True


def _both_sinks_secret(raw: str) -> None:
    assert opinion_is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is True
    assert opinion_is_secret_name(raw, sink=NameSink.LOG) is True


@pytest.mark.parametrize(
    "raw",
    [
        "to%ken",
        "t%oken",
        "tok%en",
        "passw%ord",
        "sec%ret",
        "card_num%ber",
        "hm%ac",
        "m%fa",
        "%ztoken",
        "token%zz",
        "to%25ken",
        "to%2Fken",
        "to%3Dken",
        "AK%TOKEN",
        "tok&#x65;n",
        "&#37;token",
        "&token;",
        "token;",
        "token=;x",
        "x/token",
        "x;token",
        "x:token",
        "x?token",
        "x#token",
        "t-o-k-e-n",
        "TOKEN",
        "accessToken",
        "p\u0430ssword",
        "p\u00edn",
        "\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44",
    ],
)
def test_hostile_name_shapes_are_secret_in_both_sinks(raw: str) -> None:
    """Kills mutant: a fixed spelling roster or missing punctuation/entity squashing."""
    _both_sinks_secret(raw)


@pytest.mark.parametrize("k", range(1, 13))
def test_repeated_percent_prefix_fails_closed_at_every_depth(k: int) -> None:
    """Kills mutant: iterative percent stripping stopping before the bounded depth."""
    _both_sinks_secret("%z" * k + "token")


@pytest.mark.parametrize("raw", ["design", "monkey", "author", "nombre", "n\u00famero", "page", "query"])
def test_quiet_names_without_encoding_stay_quiet(raw: str) -> None:
    """Quiet row: the widening never condemns ordinary names that carry no encoding."""
    assert opinion_is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is False
    assert opinion_is_secret_name(raw, sink=NameSink.LOG) is False
    assert is_secret_name(raw) is False


def test_zipcode_split_by_sink_is_preserved() -> None:
    """Quiet contract: LOG substring masks, CALLER_VISIBLE segment-exact does not."""
    assert is_secret_name("zipcode", sink=NameSink.LOG) is True
    assert is_secret_name("zipcode", sink=NameSink.CALLER_VISIBLE) is False


# ---------------------------------------------------------------- deterministic work counts


def _measure(action: Callable[[], object]) -> int:
    from tests._probe_counters import trace_work

    with trace_work() as ledger:
        action()
    return ledger.events


_STRICT_NAME_ROWS = (
    ("separator_window", lambda k: "to" + "\u00b7" * k + "ken", True),
    ("entity_marks", lambda k: "token" + "&#x2e;" * k, True),
    ("nonascii_window", lambda k: "to" + "\u00e9" * k + "ken", True),
    ("camel_windows", lambda k: "a_" * k + "token", True),
)


@pytest.mark.parametrize(
    ("label", "builder", "expected"), _STRICT_NAME_ROWS, ids=[row[0] for row in _STRICT_NAME_ROWS]
)
@pytest.mark.parametrize("sink", (NameSink.CALLER_VISIBLE, NameSink.LOG))
def test_is_secret_name_work_count_is_strict_linear_and_outcome_checked(
    label: str, builder, expected: bool, sink: NameSink
) -> None:
    """Kills mutant: hollow early-return percent rows with no decode/window work growth."""
    from tests._probe_counters import assert_linear_work

    single_value = builder(24)
    doubled_value = builder(48)
    assert opinion_is_secret_name(single_value, sink=sink) is expected
    assert opinion_is_secret_name(doubled_value, sink=sink) is expected
    single = _measure(lambda: opinion_is_secret_name(single_value, sink=sink))
    doubled = _measure(lambda: opinion_is_secret_name(doubled_value, sink=sink))
    assert doubled > single, (label, sink, single, doubled)
    assert_linear_work(single, doubled, len(doubled_value))


_STRICT_URL_ROWS = (
    (
        "encoded_secret_pairs",
        lambda k: "https://e.test/p?" + "&".join(["page=%2541"] * (k - 1) + ["to%3Bken=%2541"]),
        "https://e.test/p?[REDACTED]",
    ),
    (
        "quiet_percent_pairs",
        lambda k: "https://e.test/p?" + "&".join(["page=%2541"] * k),
        None,
    ),
)


@pytest.mark.parametrize("label", [row[0] for row in _STRICT_URL_ROWS])
def test_redact_url_work_count_is_strict_linear_and_outcome_checked(label: str) -> None:
    """Kills mutant: hollow early-return URL rows that skip decode/normalize/window work."""
    from tests._probe_counters import assert_linear_work

    builder = {row[0]: row[1] for row in _STRICT_URL_ROWS}[label]
    expected = {row[0]: row[2] for row in _STRICT_URL_ROWS}[label]
    single_url = builder(24)
    doubled_url = builder(48)
    single_out = redact_url(single_url)
    doubled_out = redact_url(doubled_url)
    assert single_out == (expected if expected is not None else single_url)
    assert doubled_out == (expected if expected is not None else doubled_url)
    single = _measure(lambda: redact_url(single_url))
    doubled = _measure(lambda: redact_url(doubled_url))
    assert doubled > single, (label, single, doubled)
    assert_linear_work(single, doubled, len(doubled_url))


_WORK_TEXTS = (
    ("tag_openers", lambda n: "<a" * (n // 2)),
    ("percent_run", lambda n: "%" * n),
    ("entity_pair", lambda n: "tok&#x65;n=" + "x" * n),
    ("nested_percent", lambda n: "notaurl?" + ("%z" * 12 + "token=CANARY") * max(1, n // 40)),
    ("quiet_url", lambda n: "https://e.test/p?q=hello" + "z" * max(0, n - 25)),
    ("field_splits", lambda n: "notaurl?" + ("a=1&b=2;c=3#d=4" * (n // 20))),
    (
        "encoded_chain",
        lambda n: "notaurl?next=" + "%25" * 8 + "3Ftoken%253DSECRET" + "x" * max(0, n - 40) + "\n",
    ),
    ("single_secret_token", lambda n: "token=" + "a" * n),
    ("long_name_percent", lambda n: "https://e.test/p?" + "a" * n + "=CANARY%20"),
)


_WORK_NAMES = (
    ("plain_segments", lambda n: "a" * n),
    ("nonascii_window", lambda n: "\u00e9" * n),
    ("log_word_scan", lambda n: ("abcdef" * (n // 6 + 1))[:n]),
    ("camel_humps", lambda n: ("aaBbCc_" * (n // 7 + 1))[:n]),
)


@pytest.mark.parametrize(("label", "builder"), _WORK_NAMES, ids=[row[0] for row in _WORK_NAMES])
@pytest.mark.parametrize("sink", (NameSink.CALLER_VISIBLE, NameSink.LOG))
def test_name_predicate_secondary_work_count_is_linear_and_observed(
    label: str, builder, sink: NameSink
) -> None:
    """Kills mutants: quadratic loops inside _matches or _carries_log_word."""
    from tests._probe_counters import assert_linear_work

    value = builder(120)
    single = _measure(lambda: is_secret_name(value, sink=sink))
    doubled = _measure(lambda: is_secret_name(value + value, sink=sink))
    assert_linear_work(single, doubled, len(value + value))


@pytest.mark.parametrize(("label", "builder"), _WORK_TEXTS, ids=[row[0] for row in _WORK_TEXTS])
@pytest.mark.parametrize("door", _TEXT_DOORS)
def test_text_door_work_count_is_linear_and_observed(label: str, builder, door) -> None:
    """Kills mutant: a whitespace or token scan whose work is quadratic in the input size."""
    from tests._probe_counters import assert_linear_work

    base = builder(120)
    single = _measure(lambda: door(base, keep_fragment=True))
    doubled = _measure(lambda: door(base + base, keep_fragment=True))
    assert_linear_work(single, doubled, len(base + base))


@pytest.mark.parametrize(
    "label",
    ("redact_url", "redact_urls_in_text", "mask_urls_for_display"),
)
def test_long_name_percent_work_count_is_linear_and_bounded(label: str) -> None:
    """Kills mutant: per-character scans on long parameter names with percent values."""
    from tests._probe_counters import assert_linear_work

    doors: dict[str, Callable[[str], str]] = {
        "redact_url": redact_url,
        "redact_urls_in_text": redact_urls_in_text,
        "mask_urls_for_display": mask_urls_for_display,
    }
    door = doors[label]
    short = "https://e.test/p?" + "a" * 480 + "=CANARY%20"
    long = "https://e.test/p?" + "a" * 1014 + "=CANARY%20"
    single = _measure(lambda: door(short))
    doubled = _measure(lambda: door(long))
    assert_linear_work(single, doubled, len(long), slack=4096)


def test_trace_ledger_counts_only_safe_url_frames() -> None:
    """Kills mutant: a ledger that counts test-frame lines or observes no package work."""
    from tests._probe_counters import trace_work

    with trace_work() as ledger:
        is_secret_name("token", sink=NameSink.CALLER_VISIBLE)
    assert ledger.events > 0
    with trace_work() as outside:
        total = sum(index for index in range(1000))
    assert total == 499500
    assert outside.events == 0


def test_traced_package_root_derives_from_imported_module():
    """Kills the old REPO_ROOT-derived root: under mutmut staging the imported
    safe_url frames live under mutants/src while REPO_ROOT is the staged tree, so
    the old root matches no frame and the tracer observes zero work."""
    from pathlib import Path

    import safe_url
    import tests._probe_counters as counters

    assert counters._safe_url_package_root() == str(Path(safe_url.__file__).resolve().parent)

    with counters.trace_work() as ledger:
        safe_url.is_secret_name("token", sink=NameSink.CALLER_VISIBLE)
    assert ledger.events > 0


def test_tracer_does_not_resolve_package_root_per_frame(monkeypatch):
    """Kills M-PER-FRAME-ROOT-LOOKUP: tracer calls _safe_url_package_root per frame.

    The tracer must read the module-level _SAFE_URL_ROOT constant once, not
    re-derive the root on every frame event (a per-frame filesystem resolve).
    """
    import safe_url
    import tests._probe_counters as counters

    def _boom() -> str:
        raise RuntimeError("_safe_url_package_root must not be called per frame")

    monkeypatch.setattr(counters, "_safe_url_package_root", _boom)

    with counters.trace_work() as ledger:
        safe_url.is_secret_name("token", sink=NameSink.CALLER_VISIBLE)
    assert ledger.events > 0


# ---------------------------------------------------------------- typed finding and admission door


def test_credential_finding_is_typed_frozen_and_shown_is_single_door() -> None:
    """Kills mutant: stringly-typed part/status or a mutable finding shared across callers."""
    from dataclasses import FrozenInstanceError

    from safe_url.redaction_outcome import CredentialFinding, UrlPart

    assert {part.value for part in UrlPart} == {"authority", "path", "query", "fragment"}
    finding = CredentialFinding(part=UrlPart.QUERY, name="token")
    assert finding.part is UrlPart.QUERY and finding.name == "token"
    field_name = "name"
    with pytest.raises(FrozenInstanceError):
        setattr(finding, field_name, "other")


@pytest.mark.parametrize(
    ("value", "part", "shown"),
    [
        ("token=SECRET", "query", "token"),
        ("q=hello&api_key=SECRET", "query", "api_key"),
        ("next=token=SECRET", "query", "[REDACTED]"),
        ("ke%79=abc", "query", "[REDACTED]"),
        ("to%ken=abc", "query", "[REDACTED]"),
        ("next=%253Ftoken%253DSECRET", "query", "[REDACTED]"),
        ("tok&#x65;n=abc", "query", "[REDACTED]"),
        ("a=1&amp;token&=SECRET", "query", "[REDACTED]"),
        ("%ztoken=x", "query", "[REDACTED]"),
        ("/token=SECRET", "path", "[REDACTED]"),
        ("#/token=SECRET", "fragment", "[REDACTED]"),
        ("?page=2", None, None),
    ],
)
def test_credential_finding_returns_clean_name_or_marker_or_none(
    value: str, part: str | None, shown: str | None
) -> None:
    """Kills mutant: an admission predicate disagreeing with redaction on clean vs ambiguous."""
    from safe_url import credential_finding as package_door
    from safe_url.redaction_outcome import CredentialFinding
    from safe_url.url_redaction import credential_finding

    for door in (credential_finding, package_door):
        finding = door(value)
        if shown is None:
            assert finding is None, (door, value, finding)
        else:
            assert isinstance(finding, CredentialFinding), (door, value, finding)
            assert finding.part.value == part, (door, value, finding)
            assert finding.shown() == shown, (door, value, finding)


@pytest.mark.parametrize("value", ["a=b%26c=d", "q=hello&page=2", "q=100%25", "notaurl"])
def test_credential_finding_unparsed_quiet_is_not_a_reference(value: str) -> None:
    """Kills mutant: unparsed quiet text returning None instead of a typed refusal."""
    from safe_url import credential_finding as package_door
    from safe_url._url_syntax import UnparseableReason
    from safe_url.redaction_outcome import UnparseableFinding
    from safe_url.url_redaction import credential_finding

    for door in (credential_finding, package_door):
        finding = door(value)
        assert isinstance(finding, UnparseableFinding), (door, value, finding)
        assert finding.reason is UnparseableReason.NOT_A_REFERENCE


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("https://e.test/p?token=SECRET", "token"),
        ("https://e.test/p?q=hello&page=2", None),
        ("https://e.test/p?%ztoken=x", "[REDACTED]"),
        ("https://e.test/p?next=%253Ftoken%253DSECRET", "[REDACTED]"),
    ],
)
def test_credential_finding_applies_the_sink_vocabulary(value: str, shown: str | None) -> None:
    """Kills mutant: the admission door ignoring the caller-visible sink."""
    from safe_url.redaction_outcome import CredentialFinding
    from safe_url.url_redaction import credential_finding

    zipcode = credential_finding("https://e.test/p?zipcode=90210")
    assert isinstance(zipcode, CredentialFinding) and zipcode.shown() == "zipcode"
    assert credential_finding("https://e.test/p?zipcode=90210", sink=NameSink.CALLER_VISIBLE) is None
    finding = credential_finding(value, sink=NameSink.CALLER_VISIBLE)
    if shown is None:
        assert finding is None
    else:
        assert isinstance(finding, CredentialFinding)
        assert finding.shown() == shown


_FORMAT_MARKS = ("\u200b", "\u00ad", "\u2060", "\u0301")


@pytest.mark.parametrize("mark", _FORMAT_MARKS)
@pytest.mark.parametrize("name", sorted(SECRET_NAME_ROSTER))
def test_unicode_format_marks_do_not_pad_a_secret_name_past_the_roster(name: str, mark: str) -> None:
    """Kills M17 unicode normalization: C*/M* format marks are ignored in non-ASCII names."""
    padded = name[:2] + mark + name[2:]
    assert opinion_is_secret_name(padded, sink=NameSink.LOG) is True
    assert opinion_is_secret_name(padded, sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name(padded) is True
