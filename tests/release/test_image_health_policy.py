"""HEALTHCHECK option policy, retry bounds and direct HealthTiming model refusals."""

from __future__ import annotations

from typing import cast

import pytest

from scripts.release import image_health
from tests.release._image_health_doubles import (
    assert_timing_refusal,
    preview_token,
    with_option,
)
from utils.image_health_model import (
    HEALTH_OPTION_FLAGS,
    MAX_HEALTHCHECK_RETRIES,
    HealthDuration,
    HealthDurationRefusal,
    HealthOption,
    HealthTiming,
    HealthTimingRefusal,
    HealthTimingRefusalReason,
)

_NS = 1_000_000_000


@pytest.mark.parametrize("token", ["0", "+0", "-0", "0s", "+0s", "-0s"])
def test_start_period_accepts_every_zero_spelling_and_derives_exact_budget(token: str) -> None:
    """Kills m25-zero-start-period-rejected and m1-fixed-60s-budget."""
    timing = image_health.parse_healthcheck(with_option("--start-period=15s", f"--start-period={token}"))
    assert timing.start_period == HealthDuration(0)
    assert timing.budget_nanoseconds == 150 * _NS


@pytest.mark.parametrize("token", ["-1ns", "-15s", "-0.000000001s"])
def test_start_period_refuses_negative_with_exact_message(token: str) -> None:
    """Kills m26-start-period-negative-accepted."""
    with pytest.raises(image_health.HealthDeclarationError) as refusal:
        image_health.parse_healthcheck(with_option("--start-period=15s", f"--start-period={token}"))
    assert str(refusal.value) == "HEALTHCHECK --start-period must be a non-negative duration"


@pytest.mark.parametrize("flag", ["interval", "timeout"])
@pytest.mark.parametrize("token", ["0", "+0", "-0", "0s", "-0s", "-1ns", "0.0s"])
def test_interval_and_timeout_refuse_zero_and_negative_with_exact_option_message(
    flag: str, token: str
) -> None:
    """Kills m27-interval-zero-accepted and m28-timeout-zero-accepted."""
    original = "--interval=30s" if flag == "interval" else "--timeout=10s"
    with pytest.raises(image_health.HealthDeclarationError) as refusal:
        image_health.parse_healthcheck(with_option(original, f"--{flag}={token}"))
    assert str(refusal.value) == f"HEALTHCHECK --{flag} must be a positive duration"


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("3", 3),
        ("03", 3),
        ("2147483647", MAX_HEALTHCHECK_RETRIES),
    ],
)
def test_retries_accepts_decimal_digits_within_bounds(token: str, expected: int) -> None:
    """Kills m56-retries-rejects-valid-digits and narrow retry grammar."""
    timing = image_health.parse_healthcheck(with_option("--retries=3", f"--retries={token}"))
    assert timing.retries == expected


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("0", f"HEALTHCHECK --retries must be between 1 and 2147483647: {preview_token('0')}"),
        ("000", f"HEALTHCHECK --retries must be between 1 and 2147483647: {preview_token('000')}"),
        (
            "2147483648",
            "HEALTHCHECK --retries must be between 1 and 2147483647: '2147483648'",
        ),
        (
            "9" * 5000,
            f"HEALTHCHECK --retries must be between 1 and 2147483647: {preview_token('9' * 5000)}",
        ),
        ("-1", f"HEALTHCHECK --retries must be a positive integer: {preview_token('-1')}"),
        ("+3", f"HEALTHCHECK --retries must be a positive integer: {preview_token('+3')}"),
        ("3.0", f"HEALTHCHECK --retries must be a positive integer: {preview_token('3.0')}"),
        ("three", f"HEALTHCHECK --retries must be a positive integer: {preview_token('three')}"),
    ],
    ids=[
        "zero",
        "zero-padded",
        "max-plus-one",
        "5000-digit-run",
        "negative",
        "plus-sign",
        "decimal",
        "word",
    ],
)
def test_retries_refuses_every_non_decimal_and_out_of_range_form_with_exact_message(
    token: str, expected: str
) -> None:
    """Kills m57-retries-accepts-any-invalid, m13-no-retry-upper-bound, and the
    retry range/format mutants m29-retries-zero-accepted through
    m33-retries-long-digit-int-conversion."""
    with pytest.raises(image_health.HealthDeclarationError) as refusal:
        image_health.parse_healthcheck(with_option("--retries=3", f"--retries={token}"))
    assert str(refusal.value) == expected


def test_retries_parse_refuses_whitespace_token_directly() -> None:
    """Kills m34-retries-whitespace-accepted on the typed parse door."""
    with pytest.raises(HealthTimingRefusal) as refusal:
        HealthTiming.parse(start_period="15s", interval="30s", timeout="10s", retries=" 3")
    assert refusal.value.option is HealthOption.RETRIES
    assert refusal.value.reason is HealthTimingRefusalReason.INVALID_RETRIES
    assert str(refusal.value) == "HEALTHCHECK --retries must be a positive integer: ' 3'"


def test_option_flag_table_covers_every_option_once() -> None:
    """Kills m35-option-flag-table-missing-row and duplicate flag spellings."""
    assert set(HEALTH_OPTION_FLAGS) == set(HealthOption)
    flags = [spec.flag for spec in HEALTH_OPTION_FLAGS.values()]
    assert flags == ["interval", "timeout", "start-period", "retries"]
    assert [HEALTH_OPTION_FLAGS[option].allow_zero for option in HealthOption] == [
        False,
        False,
        True,
        False,
    ]


def test_budget_nanoseconds_is_exact_integer_arithmetic_for_fractional_interval() -> None:
    """Kills m36-budget-rounds-nanoseconds and ignored-field budget mutants."""
    timing = image_health.parse_healthcheck(with_option("--interval=30s", "--interval=30.5s"))
    assert timing.budget_nanoseconds == 166_500_000_000
    assert timing.budget_seconds == 166.5
    assert timing.timeout_seconds == 10.0
    tiny = HealthTiming(
        HealthDuration(0),
        HealthDuration(1),
        HealthDuration(1),
        1,
    )
    assert tiny.budget_nanoseconds == 30 * _NS + 2
    assert tiny.timeout_seconds == 1 / _NS


def test_direct_health_timing_construction_refuses_raw_and_wrong_typed_fields() -> None:
    """Kills m37-health-timing-bypass-type-check and m38-direct-retries-type-bypass."""
    start, interval, timeout = (
        HealthDuration(15 * _NS),
        HealthDuration(30 * _NS),
        HealthDuration(10 * _NS),
    )
    cases = [
        (
            lambda: HealthTiming(cast(HealthDuration, 15.0), interval, timeout, 3),
            HealthOption.START_PERIOD,
            HealthTimingRefusalReason.INVALID_TYPE,
            "HEALTHCHECK --start-period must be a HealthDuration",
        ),
        (
            lambda: HealthTiming(start, cast(HealthDuration, 30.0), timeout, 3),
            HealthOption.INTERVAL,
            HealthTimingRefusalReason.INVALID_TYPE,
            "HEALTHCHECK --interval must be a HealthDuration",
        ),
        (
            lambda: HealthTiming(start, interval, cast(HealthDuration, 10), 3),
            HealthOption.TIMEOUT,
            HealthTimingRefusalReason.INVALID_TYPE,
            "HEALTHCHECK --timeout must be a HealthDuration",
        ),
        (
            lambda: HealthTiming(start, interval, timeout, cast(int, True)),
            HealthOption.RETRIES,
            HealthTimingRefusalReason.INVALID_TYPE,
            "HEALTHCHECK --retries must be an int",
        ),
        (
            lambda: HealthTiming(start, interval, timeout, cast(int, 3.0)),
            HealthOption.RETRIES,
            HealthTimingRefusalReason.INVALID_TYPE,
            "HEALTHCHECK --retries must be an int",
        ),
    ]
    for make_timing, option, reason, message in cases:
        assert_timing_refusal(make_timing, option, reason, message)


def test_direct_health_timing_construction_refuses_policy_violations_with_typed_reason() -> None:
    """Kills m39-health-timing-bypass-policy-check and direct range/retry bypass mutants."""
    cases = [
        (
            lambda: HealthTiming(HealthDuration(-1), HealthDuration(30 * _NS), HealthDuration(10 * _NS), 3),
            HealthOption.START_PERIOD,
            HealthTimingRefusalReason.NEGATIVE_DURATION,
            "HEALTHCHECK --start-period must be a non-negative duration",
        ),
        (
            lambda: HealthTiming(HealthDuration(0), HealthDuration(0), HealthDuration(10 * _NS), 3),
            HealthOption.INTERVAL,
            HealthTimingRefusalReason.NON_POSITIVE_DURATION,
            "HEALTHCHECK --interval must be a positive duration",
        ),
        (
            lambda: HealthTiming(HealthDuration(0), HealthDuration(30 * _NS), HealthDuration(-1), 3),
            HealthOption.TIMEOUT,
            HealthTimingRefusalReason.NON_POSITIVE_DURATION,
            "HEALTHCHECK --timeout must be a positive duration",
        ),
        (
            lambda: HealthTiming(HealthDuration(0), HealthDuration(30 * _NS), HealthDuration(10 * _NS), 0),
            HealthOption.RETRIES,
            HealthTimingRefusalReason.RETRIES_OUT_OF_RANGE,
            "HEALTHCHECK --retries must be between 1 and 2147483647: 0",
        ),
        (
            lambda: HealthTiming(
                HealthDuration(0),
                HealthDuration(30 * _NS),
                HealthDuration(10 * _NS),
                MAX_HEALTHCHECK_RETRIES + 1,
            ),
            HealthOption.RETRIES,
            HealthTimingRefusalReason.RETRIES_OUT_OF_RANGE,
            "HEALTHCHECK --retries must be between 1 and 2147483647: 2147483648",
        ),
    ]
    for make_timing, option, reason, message in cases:
        assert_timing_refusal(make_timing, option, reason, message)


def test_direct_health_duration_constructor_refuses_bad_type_and_out_of_range() -> None:
    """Kills m13-remove-derived-budget-guard and m13-accept-inf-budget."""
    with pytest.raises(HealthDurationRefusal) as bad_type:
        HealthDuration(True)
    assert str(bad_type.value) == "HealthDuration nanoseconds must be an int"
    for value in (1 << 63, -(1 << 63) - 1):
        with pytest.raises(HealthDurationRefusal) as refusal:
            HealthDuration(value)
        assert str(refusal.value) == f"HealthDuration nanoseconds outside int64 range: {value}"
