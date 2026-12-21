"""Typed parsers for pytest.ini timeout and compose duration values (#2467)."""

from __future__ import annotations

import sys
from math import isfinite
from pathlib import Path

import pytest

from tests._probe_counters import ProbedText
from tests.ci._egress_health import DeadlineDerivationError, parse_duration
from tests.ci.test_egress_runtime_proof import bounded_pytest_timeout


def _write_ini(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "pytest.ini"
    path.write_text(content, encoding="utf-8")
    return path


def _timeout_refusal(tmp_path: Path, raw: str) -> str:
    path = _write_ini(tmp_path, f"[pytest]\ntimeout = {raw}\n")
    with pytest.raises(DeadlineDerivationError) as caught:
        bounded_pytest_timeout(path)
    return str(caught.value)


@pytest.mark.parametrize(
    ("content", "seconds"),
    [
        ("[pytest]\ntimeout = 42\n", 42.0),
        ("[pytest]\ntimeout=42\n", 42.0),
        ("[pytest]\n  timeout = 42  \n", 42.0),
        ("[pytest]\ntimeout = 0\n", 0.0),
    ],
)
def test_bounded_pytest_timeout_reads_only_the_pytest_section_value(
    tmp_path: Path, content: str, seconds: float
) -> None:
    """Kills timeout-whole-file-scan and noninteger-coerced mutants: typed [pytest] timeout."""
    assert bounded_pytest_timeout(_write_ini(tmp_path, content)) == seconds


def test_bounded_pytest_timeout_reads_the_real_pytest_ini() -> None:
    """Kills missing-fallback-default mutants: the declared pytest.ini timeout is 120.0."""
    assert bounded_pytest_timeout() == 120.0


@pytest.mark.parametrize(
    "content",
    [
        "[pytest]\naddopts = -q\n",
        "[other]\ntimeout = 5\n",
        "[other]\ntimeout = 5\n[pytest]\naddopts = -q\n",
        "[tool:pytest]\ntimeout = 5\n",
        "[pytest]\n",
        "[DEFAULT]\ntimeout = 5\n[pytest]\naddopts = -q\n",
        "[pytest]\nTIMEOUT = 5\n",
    ],
    ids=[
        "missing-timeout",
        "only-other-section",
        "other-then-pytest",
        "tool-pytest",
        "empty-pytest",
        "default-no-inherit",
        "uppercase-key",
    ],
)
def test_bounded_pytest_timeout_refuses_absent_pytest_timeout(tmp_path: Path, content: str) -> None:
    """Kills timeout-whole-file-scan, casefolded-key and default-section-inherited mutants."""
    path = _write_ini(tmp_path, content)
    with pytest.raises(DeadlineDerivationError) as caught:
        bounded_pytest_timeout(path)
    assert str(caught.value) == f"{path} declares no timeout"


@pytest.mark.parametrize(
    "raw",
    ["12.5", "abc", "-1", "", "1٢", "30 # comment", "+1"],
    ids=["decimal", "letters", "negative", "empty", "unicode-digit", "inline-comment", "plus"],
)
def test_bounded_pytest_timeout_refuses_non_whole_non_ascii_values(tmp_path: Path, raw: str) -> None:
    """Kills noninteger-coerced and unicode-digit-accepted mutants with the exact raw refusal."""
    assert _timeout_refusal(tmp_path, raw) == f"timeout {raw!r} is not an unsigned whole number of seconds"


@pytest.mark.parametrize("digits", [309, 400], ids=["309-digits", "400-digits"])
def test_bounded_pytest_timeout_refuses_unrepresentable_whole_numbers(tmp_path: Path, digits: int) -> None:
    """Kills timeout-overflow mutant: huge digits raise DeadlineDerivationError, never OverflowError."""
    raw = "9" * digits
    assert _timeout_refusal(tmp_path, raw) == f"timeout {raw!r} is not finite"


def test_bounded_pytest_timeout_refuses_duplicate_option_strictly(tmp_path: Path) -> None:
    """Kills duplicate-last-wins and malformed-tolerated mutants: strict parser error names path."""
    path = _write_ini(tmp_path, "[pytest]\ntimeout = 5\ntimeout = 6\n")
    with pytest.raises(DeadlineDerivationError) as caught:
        bounded_pytest_timeout(path)
    assert str(caught.value) == (
        f"{path}: While reading from '{path}' [line  3]: option 'timeout' in section 'pytest' already exists"
    )


def test_bounded_pytest_timeout_refuses_malformed_header_naming_path(tmp_path: Path) -> None:
    """Kills malformed-tolerated and uncaught configparser-error mutants with path and error."""
    path = _write_ini(tmp_path, "pytest\ntimeout = 5\n")
    with pytest.raises(DeadlineDerivationError) as caught:
        bounded_pytest_timeout(path)
    assert str(caught.value) == (
        f"{path}: File contains no section headers.\nfile: '{path}', line: 1\n'pytest\\n'"
    )


def test_bounded_pytest_timeout_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    """Missing config still fails as FileNotFoundError naming the requested path."""
    missing = tmp_path / "missing.ini"
    with pytest.raises(FileNotFoundError) as caught:
        bounded_pytest_timeout(missing)
    assert caught.value.filename == str(missing)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("30s", 30.0),
        ("1m30s", 90.0),
        ("500ms", 0.5),
        ("2h", 7200.0),
        ("0.5s", 0.5),
        ("0s", 0.0),
        ("  30s  ", 30.0),
        ("1ns", 1e-9),
        ("1us", 1e-6),
        ("1m", 60.0),
        ("1ms", 0.001),
        ("1.5m", 90.0),
        ("0.3s", 0.3),
        ("0.7s", 0.7),
        ("0.001s", 0.001),
        ("0.0001s", 0.0001),
        ("1h30m15s", 5415.0),
    ],
)
def test_compose_durations_parse_to_seconds(text: str, seconds: float) -> None:
    """Kills seconds-only, unit-order and fraction-float-drift mutants across the duration vocabulary."""
    assert parse_duration(text) == seconds


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "30s30",
        "1m 30s",
        "1d",
        "30S",
        "ms",
        ".5s",
        "1.s",
        "1٢s",
        "-1s",
        "1e3s",
        "half a minute",
        "1",
        "1n",
        "1nx",
        "1.5",
        "30s,1m",
    ],
)
def test_unparsable_compose_durations_are_refused_with_exact_text(text: str) -> None:
    """Kills duration-unknown-unit-accepted, trailing-garbage and unicode-digit-accepted mutants."""
    with pytest.raises(DeadlineDerivationError) as caught:
        parse_duration(text)
    assert str(caught.value) == f"unparsable compose duration {text!r}"


@pytest.mark.parametrize("digits", [309, 400], ids=["309-digits", "400-digits"])
def test_unparsable_duration_overflow_is_refused_with_exact_text(digits: int) -> None:
    """Kills duration-overflow mutant: huge digit count raises DeadlineDerivationError, not OverflowError."""
    text = "9" * digits + "s"
    with pytest.raises(DeadlineDerivationError) as caught:
        parse_duration(text)
    assert str(caught.value) == f"unparsable compose duration {text!r}"


def test_bounded_pytest_timeout_refuses_digits_past_the_interpreter_limit(tmp_path: Path) -> None:
    """Kills timeout-valueerror-uncaught mutant: limit+1 digits raise DeadlineDerivationError."""
    raw = "9" * (sys.get_int_max_str_digits() + 1)
    assert _timeout_refusal(tmp_path, raw) == f"timeout {raw!r} is not finite"


def test_bounded_pytest_timeout_accepts_largest_finite_whole_number(tmp_path: Path) -> None:
    """Kills overflow-only-clamp mutants: the finite neighbour below the overflow edge is accepted."""
    raw = "9" * 308
    value = bounded_pytest_timeout(_write_ini(tmp_path, f"[pytest]\ntimeout = {raw}\n"))
    assert isfinite(value)
    assert value == float(int(raw))


def test_parse_duration_accepts_largest_finite_component() -> None:
    """Kills finite-refused-at-threshold mutants: the finite neighbour below overflow is accepted."""
    text = "9" * 308 + "s"
    value = parse_duration(text)
    assert isfinite(value)
    assert value == float(int(text.removesuffix("s")))


def test_parse_duration_refuses_accumulated_non_finite_total() -> None:
    """Kills total-unchecked mutant: two finite components whose sum overflows are refused."""
    text = ("9" * 308 + "s") * 2
    with pytest.raises(DeadlineDerivationError) as caught:
        parse_duration(text)
    assert str(caught.value) == f"unparsable compose duration {text!r}"


def test_parse_duration_reads_each_character_once_and_scales_doubly() -> None:
    """Kills lookahead-order and quadratic-read mutants: indexed reads equal len and double at 2n."""
    small_text = "1m" * 3
    large_text = "1m" * 6
    assert len(large_text) == 2 * len(small_text)
    small, large = ProbedText(small_text), ProbedText(large_text)
    assert parse_duration(small) == 180.0
    assert parse_duration(large) == 360.0
    small_reads = sum(small.probes)
    large_reads = sum(large.probes)
    assert small_reads == len(small_text)
    assert large_reads == len(large_text)
    assert large_reads == 2 * small_reads
