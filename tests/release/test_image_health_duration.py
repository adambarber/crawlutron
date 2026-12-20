"""Exact Go-duration grammar, bounds, option policy and typed HealthTiming constructions."""

from __future__ import annotations

import pytest

from tests.release._image_health_doubles import (
    assert_healthcheck_refusal,
    assert_timing_refusal,
    with_option,
)
from utils.image_health_model import (
    HEALTH_DURATION_MAX_NANOSECONDS,
    HEALTH_DURATION_MIN_NANOSECONDS,
    HealthDuration,
    HealthOption,
    HealthTimingRefusalReason,
)

_NS = 1_000_000_000
_MAX_GO_DURATION = "2562047h47m16.854775807s"
_MIN_GO_DURATION = "-2562047h47m16.854775808s"


def _expected_invalid(flag: str, preview: str) -> str:
    return f"HEALTHCHECK --{flag} has an invalid duration: {preview}"


def _expected_range(flag: str, preview: str) -> str:
    return f"HEALTHCHECK --{flag} is outside the int64-nanosecond range: {preview}"


def _parse_ok(token: str) -> HealthDuration:
    try:
        return HealthDuration.parse(token, HealthOption.START_PERIOD)
    except Exception as exc:
        pytest.fail(f"expected valid duration, got {type(exc).__name__}: {exc}")


@pytest.mark.parametrize("token", ["0", "+0", "-0"])
def test_duration_zero_literal_after_optional_sign_is_zero(token: str) -> None:
    """Kills m19-zero-special-before-sign: signed zero literals stay zero."""
    assert _parse_ok(token) == HealthDuration(0)


@pytest.mark.parametrize(
    ("token", "expected_ns"),
    [
        ("0s", 0),
        ("+0s", 0),
        ("-0s", 0),
        ("00s", 0),
        ("1ns", 1),
        ("1us", 1_000),
        ("1µs", 1_000),
        ("1μs", 1_000),
        ("1ms", 1_000_000),
        ("1s", _NS),
        ("1m", 60 * _NS),
        ("1h", 3600 * _NS),
        ("1m30s", 90 * _NS),
        ("1h2m3s4ms5us6ns", 3723_004_005_006),
        ("+30s", 30 * _NS),
        ("30.s", 30 * _NS),
        (".5s", 500_000_000),
        ("1.5h", 5400 * _NS),
        ("1h30.5m", 5430 * _NS),
        (_MAX_GO_DURATION, HEALTH_DURATION_MAX_NANOSECONDS),
        (_MIN_GO_DURATION, HEALTH_DURATION_MIN_NANOSECONDS),
        ("-9223372036854775808ns", HEALTH_DURATION_MIN_NANOSECONDS),
    ],
    ids=[
        "zero-s",
        "plus-zero-s",
        "minus-zero-s",
        "double-zero-s",
        "nanoseconds",
        "micro-ascii",
        "micro-sign",
        "micro-greek",
        "milliseconds",
        "seconds",
        "minutes",
        "hours",
        "compound",
        "all-units-compound",
        "plus-sign",
        "trailing-dot",
        "leading-dot",
        "fractional-hours",
        "mixed-compound",
        "positive-max",
        "negative-min",
        "negative-min-literal",
    ],
)
def test_go_duration_grammar_accepts_every_unit_sign_and_max_min_boundary(
    token: str, expected_ns: int
) -> None:
    """Kills m15-go-duration-no-greek-mu, m15-go-duration-reject-plus-sign, m42-negative-min-rejected."""
    assert _parse_ok(token) == HealthDuration(expected_ns)


@pytest.mark.parametrize(
    ("token", "expected_ns"),
    [
        ("0.000000001s", 1),
        ("0.0000000009s", 0),
        ("0.0000000005s", 0),
        ("0.0000000019s", 1),
        ("1.0000000009s", _NS),
        ("1.9999999999s", 1_999_999_999),
        ("1.234567891s", 1_234_567_891),
        ("0.5ns", 0),
        ("1.9ns", 1),
        ("1.5us", 1_500),
        ("1.5µs", 1_500),
        ("1.5μs", 1_500),
        ("2.5m", 150 * _NS),
    ],
    ids=[
        "one-nanosecond-fraction",
        "sub-nanosecond-900ps",
        "half-nanosecond",
        "truncated-1.9ns",
        "fraction-truncated-from-second",
        "fraction-below-next-second",
        "exact-millisecond-fraction",
        "half-ns-unit",
        "1.9-ns-unit",
        "fraction-ascii-micro",
        "fraction-sign-micro",
        "fraction-greek-micro",
        "fraction-minute",
    ],
)
def test_go_duration_fractional_rows_match_go_differential_and_truncation_oracle(
    token: str, expected_ns: int
) -> None:
    """Kills m43-fraction-rounds-instead-of-truncating and the exact truncation oracle rows."""
    assert _parse_ok(token).nanoseconds == expected_ns


def test_long_fraction_keeps_exact_truncation_in_linear_state() -> None:
    """Kills m44-fraction-caps-digits: 100 fractional 3s still floor to 333333333ns."""
    token = "0." + "3" * 100 + "s"
    assert _parse_ok(token).nanoseconds == 333_333_333


@pytest.mark.parametrize(
    ("token", "preview"),
    [
        ("00", "'00'"),
        ("+00", "'+00'"),
        ("-00", "'-00'"),
        ("0.0", "'0.0'"),
        ("+", "'+'"),
        ("-", "'-'"),
        (".", "'.'"),
        (".s", "'.s'"),
        ("30", "'30'"),
        ("1.5", "'1.5'"),
        ("1e3s", "'1e3s'"),
        ("1E3s", "'1E3s'"),
        ("1_0s", "'1_0s'"),
        ("١s", "'١s'"),
        ("1١s", "'1١s'"),
        ("1s-2s", "'1s-2s'"),
        ("++1s", "'++1s'"),
        ("--1s", "'--1s'"),
        ("1.2.3s", "'1.2.3s'"),
        ("1..2s", "'1..2s'"),
        ("1S", "'1S'"),
        ("1MS", "'1MS'"),
        ("inf", "'inf'"),
        ("NaN", "'NaN'"),
        ("1s\x00", "'1s\\x00'"),
    ],
    ids=[
        "double-zero",
        "signed-double-zero",
        "negative-double-zero",
        "dot-without-unit",
        "plus-only",
        "minus-only",
        "dot-only",
        "dot-s",
        "bare-number",
        "bare-fraction",
        "exponent-lower",
        "exponent-upper",
        "underscore",
        "arabic-indic-digit",
        "mixed-arabic-digit",
        "component-signed",
        "double-plus",
        "double-minus",
        "two-dots",
        "dot-dot",
        "upper-s",
        "upper-ms",
        "inf",
        "nan",
        "nul",
    ],
)
def test_duration_grammar_refuses_each_non_go_form_with_exact_message(token: str, preview: str) -> None:
    """Kills m45-duration-accepts-any-invalid, m20-double-zero-accepted,
    m22-duration-underscore-accepted, m23-duration-exponent-accepted,
    m24-duration-unicode-digits-accepted and m12-regex-residue-parser."""
    assert_healthcheck_refusal(
        with_option("--interval=30s", f"--interval={token}"),
        _expected_invalid("interval", preview),
    )


@pytest.mark.parametrize(
    ("token", "preview"),
    [
        ("2562047h47m16.854775808s", "'2562047h47m16.854775808s'"),
        ("2562047h47m16s854775808ns", "'2562047h47m16s854775808ns'"),
        ("9223372037s", "'9223372037s'"),
        ("9223372036854775808ns", "'9223372036854775808ns'"),
        ("9223372036.9s", "'9223372036.9s'"),
        ("9" * 5000 + "s", "'9999999999999999...<5001 chars>'"),
        ("1" + "0" * 400 + "s", "'1000000000000000...<402 chars>'"),
        ("2562047h47m16.854775808s0ns", "'2562047h47m16.854775808s0ns'"),
    ],
    ids=[
        "one-ns-over-max-compound",
        "one-ns-over-max-subcomponent",
        "seconds-over-max",
        "literal-over-max",
        "fractional-seconds-over-max",
        "5000-digit-overflow",
        "400-digit-overflow",
        "compound-over-max",
    ],
)
def test_duration_range_refuses_positive_overflow_with_exact_message(token: str, preview: str) -> None:
    """Kills m15-go-duration-no-range-guard and m41-positive-max-plus-one-allowed."""
    assert_healthcheck_refusal(
        with_option("--interval=30s", f"--interval={token}"),
        _expected_range("interval", preview),
    )


@pytest.mark.parametrize(
    ("token", "preview"),
    [
        ("", "''"),
        (" 1s", "' 1s'"),
        ("1s ", "'1s '"),
        ("1 s", "'1 s'"),
        ("1\t2s", "'1\\t2s'"),
        ("\n1s", "'\\n1s'"),
    ],
    ids=["empty", "leading-space", "trailing-space", "inner-space", "tab", "newline"],
)
def test_duration_parse_refuses_empty_and_whitespace_tokens_directly(token: str, preview: str) -> None:
    """Kills m21-duration-whitespace-accepted and m45-duration-accepts-any-invalid."""
    assert_timing_refusal(
        lambda: HealthDuration.parse(token, HealthOption.START_PERIOD),
        HealthOption.START_PERIOD,
        HealthTimingRefusalReason.INVALID_DURATION,
        _expected_invalid("start-period", preview),
    )


def test_duration_parse_refuses_retries_option_as_wrong_grammar() -> None:
    """Kills m45-duration-accepts-any-invalid on the non-duration option guard."""
    assert_timing_refusal(
        lambda: HealthDuration.parse("3", HealthOption.RETRIES),
        HealthOption.RETRIES,
        HealthTimingRefusalReason.INVALID_DURATION,
        _expected_invalid("retries", "'3'"),
    )


def test_duration_range_accepts_exact_negative_min() -> None:
    """Kills m42-negative-min-rejected on the negative int64 boundary."""
    assert _parse_ok(_MIN_GO_DURATION).nanoseconds == HEALTH_DURATION_MIN_NANOSECONDS


@pytest.mark.parametrize(
    ("token", "preview"),
    [
        ("-2562047h47m16.854775809s", "'-2562047h47m16.854775809s'"),
        ("-9223372036854775809ns", "'-9223372036854775809ns'"),
    ],
    ids=["compound-below-min", "literal-below-min"],
)
def test_duration_range_refuses_negative_below_min(token: str, preview: str) -> None:
    """Kills m15-go-duration-no-range-guard on the negative int64 overflow side."""
    assert_timing_refusal(
        lambda: HealthDuration.parse(token, HealthOption.START_PERIOD),
        HealthOption.START_PERIOD,
        HealthTimingRefusalReason.DURATION_OUT_OF_RANGE,
        _expected_range("start-period", preview),
    )
