"""The release image health model: typed states, timings and refusal errors.

These records are frozen dataclasses and enums in the library layer because
``scripts/`` is sealed against classes; ``scripts.release.image_health`` owns the parser.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum, auto

HEALTH_BUDGET_MARGIN_SECONDS = 30
#: Docker's retries option is a positive int count; bound at signed 32-bit.
MAX_HEALTHCHECK_RETRIES = (1 << 31) - 1
#: Go time.ParseDuration's int64-nanosecond duration ceiling.
MAX_HEALTHCHECK_DURATION_NANOSECONDS = (1 << 63) - 1


class HealthOption(Enum):
    """One Dockerfile HEALTHCHECK option token."""

    INTERVAL = auto()
    TIMEOUT = auto()
    START_PERIOD = auto()
    RETRIES = auto()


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


@dataclass(frozen=True)
class HealthTiming:
    """The Dockerfile's healthcheck fields and their derived worst-case wait."""

    start_period_seconds: float
    interval_seconds: float
    timeout_seconds: float
    retries: int

    def _raw_budget(self) -> float:
        return (
            self.start_period_seconds
            + self.retries * (self.interval_seconds + self.timeout_seconds)
            + HEALTH_BUDGET_MARGIN_SECONDS
        )

    def __post_init__(self) -> None:
        """Validate the fields and the derived budget before any wait can use it."""
        if (
            self.start_period_seconds < 0
            or self.interval_seconds <= 0
            or self.timeout_seconds <= 0
            or self.retries < 1
        ):
            raise HealthDeclarationError(
                "HEALTHCHECK --start-period/--interval/--timeout/--retries declare invalid timing fields"
            )
        try:
            budget = self._raw_budget()
        except OverflowError as exc:
            raise HealthDeclarationError(
                "HEALTHCHECK --start-period/--interval/--timeout/--retries derive an unrepresentable budget"
            ) from exc
        if not math.isfinite(budget):
            raise HealthDeclarationError(
                "HEALTHCHECK --start-period/--interval/--timeout/--retries derive a non-finite budget"
            )

    @property
    def budget_seconds(self) -> float:
        """Docker's worst-case unhealthy time plus the named margin."""
        return self._raw_budget()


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
