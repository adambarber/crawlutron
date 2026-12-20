"""The release image health model: typed states, durations, timings and refusal errors.

These records are frozen dataclasses and enums in the library layer because
``scripts/`` is sealed against classes; ``scripts.release`` owns the parsers.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

HEALTH_BUDGET_MARGIN_SECONDS = 30
_HEALTH_NANOSECONDS_PER_SECOND = 1_000_000_000
HEALTH_BUDGET_MARGIN_NANOSECONDS = HEALTH_BUDGET_MARGIN_SECONDS * _HEALTH_NANOSECONDS_PER_SECOND
#: Docker's retries option is a positive int count; bound at signed 32-bit.
MAX_HEALTHCHECK_RETRIES = (1 << 31) - 1
#: Go time.ParseDuration's int64-nanosecond duration bounds.
HEALTH_DURATION_MIN_NANOSECONDS = -(1 << 63)
HEALTH_DURATION_MAX_NANOSECONDS = (1 << 63) - 1
_HEALTH_DURATION_ABSOLUTE_MAX_NANOSECONDS = 1 << 63

_DURATION_UNITS: dict[str, int] = {
    "ns": 1,
    "us": 1_000,
    "µs": 1_000,
    "μs": 1_000,
    "ms": 1_000_000,
    "s": 1_000_000_000,
    "m": 60 * 1_000_000_000,
    "h": 3600 * 1_000_000_000,
}


class HealthOption(Enum):
    """One Dockerfile HEALTHCHECK option token."""

    INTERVAL = auto()
    TIMEOUT = auto()
    START_PERIOD = auto()
    RETRIES = auto()


class HealthValueKind(Enum):
    """The grammar a HEALTHCHECK option value must satisfy."""

    DURATION = auto()
    RETRIES = auto()


class HealthTimingRefusalReason(Enum):
    """Typed reasons a HEALTHCHECK option value or timing field is refused."""

    INVALID_TYPE = auto()
    INVALID_DURATION = auto()
    DURATION_OUT_OF_RANGE = auto()
    NEGATIVE_DURATION = auto()
    NON_POSITIVE_DURATION = auto()
    INVALID_RETRIES = auto()
    RETRIES_OUT_OF_RANGE = auto()


@dataclass(frozen=True)
class HealthOptionFlag:
    """One option's flag spelling, value grammar and zero policy."""

    flag: str
    kind: HealthValueKind
    allow_zero: bool


#: The one option-flag table: spelling, grammar kind and zero policy per option.
HEALTH_OPTION_FLAGS: dict[HealthOption, HealthOptionFlag] = {
    HealthOption.INTERVAL: HealthOptionFlag("interval", HealthValueKind.DURATION, False),
    HealthOption.TIMEOUT: HealthOptionFlag("timeout", HealthValueKind.DURATION, False),
    HealthOption.START_PERIOD: HealthOptionFlag("start-period", HealthValueKind.DURATION, True),
    HealthOption.RETRIES: HealthOptionFlag("retries", HealthValueKind.RETRIES, False),
}


class HeredocScan(Enum):
    """Whether one logical Dockerfile instruction carries an executable heredoc."""

    QUIET = auto()
    HEREDOC = auto()


@dataclass(frozen=True)
class LogicalInstruction:
    """One assembled Dockerfile instruction and its heredoc classification."""

    text: str
    heredoc: HeredocScan
    unterminated_continuation: bool = False


class DockerStatus(Enum):
    """Docker .State.Status, translated at the inspect JSON boundary."""

    CREATED = auto()
    RUNNING = auto()
    EXITED = auto()
    DEAD = auto()
    UNKNOWN = auto()


class HealthPhase(Enum):
    """Docker .State.Health.Status, translated at the inspect JSON boundary."""

    STARTING = auto()
    HEALTHY = auto()
    UNHEALTHY = auto()
    MISSING = auto()
    UNKNOWN = auto()


class HealthRefusalReason(Enum):
    """Every smoke health-wait refusal the parser classifies."""

    NEVER_STARTED = auto()
    EXITED = auto()
    UNHEALTHY = auto()
    TIMEOUT_STARTING = auto()
    TIMEOUT_NO_HEALTH = auto()
    TIMEOUT_HEALTHY_UNREACHABLE = auto()
    TIMEOUT_UNKNOWN_HEALTH = auto()
    INSPECT_REFUSED = auto()
    INSPECT_MALFORMED = auto()
    BUDGET_REFUSAL = auto()


_PREVIEW_LIMIT = 32
_PREVIEW_PREFIX = 16


def _truncate_preview(value: str) -> str:
    """The capped prefix and character count for one hostile oversized token."""
    return f"{value[:_PREVIEW_PREFIX]}...<{len(value)} chars>"


def preview_repr(value: str) -> str:
    """Quote a refusal token, capping hostile oversized tokens at 32 characters."""
    return repr(value) if len(value) <= _PREVIEW_LIMIT else repr(_truncate_preview(value))


def preview_raw(value: str) -> str:
    """Cap a raw refusal detail at 32 characters without adding quotes."""
    return value if len(value) <= _PREVIEW_LIMIT else _truncate_preview(value)


class HealthDurationRefusal(ValueError):
    """A HealthDuration constructor received a non-int or out-of-range nanosecond count."""


class HealthTimingRefusal(ValueError):
    """A typed refusal naming the HEALTHCHECK option and its refusal reason."""

    def __init__(
        self,
        option: HealthOption,
        reason: HealthTimingRefusalReason,
        preview: str = "",
    ) -> None:
        self.option = option
        self.reason = reason
        self.preview = preview
        super().__init__(_refusal_text(option, reason, preview))


def _refusal_text(option: HealthOption, reason: HealthTimingRefusalReason, preview: str) -> str:
    """The exact one-line message for one typed HEALTHCHECK option refusal."""
    spec = HEALTH_OPTION_FLAGS[option]
    if reason is HealthTimingRefusalReason.INVALID_TYPE:
        expected = "an int" if spec.kind is HealthValueKind.RETRIES else "a HealthDuration"
        return f"HEALTHCHECK --{spec.flag} must be {expected}"
    if reason is HealthTimingRefusalReason.INVALID_DURATION:
        return f"HEALTHCHECK --{spec.flag} has an invalid duration: {preview}"
    if reason is HealthTimingRefusalReason.DURATION_OUT_OF_RANGE:
        return f"HEALTHCHECK --{spec.flag} is outside the int64-nanosecond range: {preview}"
    if reason is HealthTimingRefusalReason.NEGATIVE_DURATION:
        return f"HEALTHCHECK --{spec.flag} must be a non-negative duration"
    if reason is HealthTimingRefusalReason.NON_POSITIVE_DURATION:
        return f"HEALTHCHECK --{spec.flag} must be a positive duration"
    if reason is HealthTimingRefusalReason.INVALID_RETRIES:
        return f"HEALTHCHECK --{spec.flag} must be a positive integer: {preview}"
    return f"HEALTHCHECK --{spec.flag} must be between 1 and {MAX_HEALTHCHECK_RETRIES}: {preview}"


@dataclass(frozen=True)
class HealthDuration:
    """Exact integer nanoseconds with Go time.ParseDuration grammar and int64 bounds."""

    nanoseconds: int

    def __post_init__(self) -> None:
        """Enforce exact integer nanoseconds within Go's int64 duration range."""
        if type(self.nanoseconds) is not int:
            raise HealthDurationRefusal("HealthDuration nanoseconds must be an int")
        if not (HEALTH_DURATION_MIN_NANOSECONDS <= self.nanoseconds <= HEALTH_DURATION_MAX_NANOSECONDS):
            raise HealthDurationRefusal(f"HealthDuration nanoseconds outside int64 range: {self.nanoseconds}")

    @classmethod
    def parse(cls, value: str, option: HealthOption) -> HealthDuration:
        """Parse a Go duration string exactly into integer nanoseconds, refusing by option."""
        spec = HEALTH_OPTION_FLAGS[option]
        if spec.kind is not HealthValueKind.DURATION:
            raise HealthTimingRefusal(option, HealthTimingRefusalReason.INVALID_DURATION, preview_repr(value))
        if not value:
            raise HealthTimingRefusal(option, HealthTimingRefusalReason.INVALID_DURATION, preview_repr(value))
        index = 0
        sign = 1
        if value[0] in "+-":
            sign = -1 if value[0] == "-" else 1
            index = 1
        if value[index:] == "0":
            return cls(0)
        if index == len(value):
            raise HealthTimingRefusal(option, HealthTimingRefusalReason.INVALID_DURATION, preview_repr(value))
        total = 0
        while index < len(value):
            character = value[index]
            if not (character == "." or "0" <= character <= "9"):
                raise HealthTimingRefusal(
                    option, HealthTimingRefusalReason.INVALID_DURATION, preview_repr(value)
                )
            whole = 0
            whole_overflowed = False
            remaining = len(value) - index
            while index < len(value) and "0" <= value[index] <= "9":
                digit = ord(value[index]) - ord("0")
                if not whole_overflowed:
                    whole = whole * 10 + digit
                    if whole > _HEALTH_DURATION_ABSOLUTE_MAX_NANOSECONDS:
                        whole_overflowed = True
                index += 1
            has_integer_digits = remaining != len(value) - index
            fraction_start = index
            fraction_end = index
            if index < len(value) and value[index] == ".":
                index += 1
                fraction_start = index
                while index < len(value) and "0" <= value[index] <= "9":
                    index += 1
                fraction_end = index
            has_fraction_digits = fraction_start != fraction_end
            if not has_integer_digits and not has_fraction_digits:
                raise HealthTimingRefusal(
                    option, HealthTimingRefusalReason.INVALID_DURATION, preview_repr(value)
                )
            unit_start = index
            while index < len(value) and value[index] != "." and not ("0" <= value[index] <= "9"):
                index += 1
            if index == unit_start:
                raise HealthTimingRefusal(
                    option, HealthTimingRefusalReason.INVALID_DURATION, preview_repr(value)
                )
            unit_ns = _DURATION_UNITS.get(value[unit_start:index])
            if unit_ns is None:
                raise HealthTimingRefusal(
                    option, HealthTimingRefusalReason.INVALID_DURATION, preview_repr(value)
                )
            if whole_overflowed or whole > _HEALTH_DURATION_ABSOLUTE_MAX_NANOSECONDS // unit_ns:
                raise HealthTimingRefusal(
                    option, HealthTimingRefusalReason.DURATION_OUT_OF_RANGE, preview_repr(value)
                )
            component = whole * unit_ns
            component += _fraction_nanoseconds(value, fraction_start, fraction_end, unit_ns)
            if component > _HEALTH_DURATION_ABSOLUTE_MAX_NANOSECONDS:
                raise HealthTimingRefusal(
                    option, HealthTimingRefusalReason.DURATION_OUT_OF_RANGE, preview_repr(value)
                )
            total += component
            if total > _HEALTH_DURATION_ABSOLUTE_MAX_NANOSECONDS:
                raise HealthTimingRefusal(
                    option, HealthTimingRefusalReason.DURATION_OUT_OF_RANGE, preview_repr(value)
                )
        if sign < 0:
            return cls(-total)
        if total > HEALTH_DURATION_MAX_NANOSECONDS:
            raise HealthTimingRefusal(
                option, HealthTimingRefusalReason.DURATION_OUT_OF_RANGE, preview_repr(value)
            )
        return cls(total)


def _fraction_nanoseconds(value: str, start: int, end: int, unit_ns: int) -> int:
    """Exact floor of fractional decimal digits times the unit, in linear time."""
    carry = 0
    for position in range(end - 1, start - 1, -1):
        digit = ord(value[position]) - ord("0")
        carry = (digit * unit_ns + carry) // 10
    return carry


def _validate_duration_policy(option: HealthOption, duration: HealthDuration) -> None:
    """Apply the option-flag zero policy to an already typed duration."""
    spec = HEALTH_OPTION_FLAGS[option]
    if spec.allow_zero:
        if duration.nanoseconds < 0:
            raise HealthTimingRefusal(option, HealthTimingRefusalReason.NEGATIVE_DURATION)
        return
    if duration.nanoseconds <= 0:
        raise HealthTimingRefusal(option, HealthTimingRefusalReason.NON_POSITIVE_DURATION)


def _parse_declared_duration(option: HealthOption, value: str) -> HealthDuration:
    """Parse one declared duration and apply its option-flag policy."""
    duration = HealthDuration.parse(value, option)
    _validate_duration_policy(option, duration)
    return duration


def _parse_declared_retries(option: HealthOption, value: str) -> int:
    """Parse decimal retry digits within 1..MAX, refusing without unbounded int conversion."""
    if not value or any(not ("0" <= character <= "9") for character in value):
        raise HealthTimingRefusal(option, HealthTimingRefusalReason.INVALID_RETRIES, preview_repr(value))
    stripped = value.lstrip("0")
    if not stripped:
        raise HealthTimingRefusal(option, HealthTimingRefusalReason.RETRIES_OUT_OF_RANGE, preview_repr(value))
    if len(stripped) > len(str(MAX_HEALTHCHECK_RETRIES)):
        raise HealthTimingRefusal(option, HealthTimingRefusalReason.RETRIES_OUT_OF_RANGE, preview_repr(value))
    retries = int(stripped)
    if retries > MAX_HEALTHCHECK_RETRIES:
        raise HealthTimingRefusal(option, HealthTimingRefusalReason.RETRIES_OUT_OF_RANGE, preview_repr(value))
    return retries


@dataclass(frozen=True)
class HealthTiming:
    """The Dockerfile's healthcheck fields and their exact derived worst-case wait."""

    start_period: HealthDuration
    interval: HealthDuration
    timeout: HealthDuration
    retries: int

    def __post_init__(self) -> None:
        """Enforce exact field types and the option-flag and retry bounds."""
        for option, value in (
            (HealthOption.START_PERIOD, self.start_period),
            (HealthOption.INTERVAL, self.interval),
            (HealthOption.TIMEOUT, self.timeout),
        ):
            if type(value) is not HealthDuration:
                raise HealthTimingRefusal(option, HealthTimingRefusalReason.INVALID_TYPE)
            _validate_duration_policy(option, value)
        if type(self.retries) is not int:
            raise HealthTimingRefusal(HealthOption.RETRIES, HealthTimingRefusalReason.INVALID_TYPE)
        if not 1 <= self.retries <= MAX_HEALTHCHECK_RETRIES:
            raise HealthTimingRefusal(
                HealthOption.RETRIES,
                HealthTimingRefusalReason.RETRIES_OUT_OF_RANGE,
                str(self.retries),
            )

    @classmethod
    def parse(
        cls,
        *,
        start_period: str,
        interval: str,
        timeout: str,
        retries: str,
    ) -> HealthTiming:
        """Parse declared option strings into a validated frozen HealthTiming."""
        interval_duration = _parse_declared_duration(HealthOption.INTERVAL, interval)
        timeout_duration = _parse_declared_duration(HealthOption.TIMEOUT, timeout)
        start_duration = _parse_declared_duration(HealthOption.START_PERIOD, start_period)
        retries_value = _parse_declared_retries(HealthOption.RETRIES, retries)
        return cls(
            start_period=start_duration,
            interval=interval_duration,
            timeout=timeout_duration,
            retries=retries_value,
        )

    @property
    def budget_nanoseconds(self) -> int:
        """Docker's worst-case unhealthy time plus the margin, exact integer ns."""
        return (
            self.start_period.nanoseconds
            + self.retries * (self.interval.nanoseconds + self.timeout.nanoseconds)
            + HEALTH_BUDGET_MARGIN_NANOSECONDS
        )

    @property
    def budget_seconds(self) -> float:
        """Derived seconds for the wait deadline."""
        return self.budget_nanoseconds / _HEALTH_NANOSECONDS_PER_SECOND

    @property
    def timeout_seconds(self) -> float:
        """Derived seconds for the bounded curl max-time."""
        return self.timeout.nanoseconds / _HEALTH_NANOSECONDS_PER_SECOND


@dataclass(frozen=True)
class ContainerHealth:
    """One container's translated Docker state, with no raw external strings."""

    status: DockerStatus
    phase: HealthPhase
    failing_streak: int
    exit_code: int | None


class HealthDeclarationError(ValueError):
    """A Dockerfile HEALTHCHECK declaration is missing, malformed or out of range."""


class HealthBudgetRefusal(ValueError):
    """The owning Dockerfile's health budget cannot be read or validated."""


class InspectStateRefusal(ValueError):
    """Docker inspect output did not decode to a JSON object State."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail
