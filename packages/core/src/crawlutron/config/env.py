"""Reading configuration from a mapping or the environment, never raising: a
typo must not fail a policy open, so each knob warns and falls back bounded. The
env faces are the mapping faces bound to ``os.environ``.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Mapping
from functools import partial

from crawlutron.config.published_env import record_published
from crawlutron.config.settings_diagnostics import warning as defer_warning
from crawlutron.runtime import process_state
from safe_url.url_redaction import redacted_marker


def parse_bool_value(raw: str | None, default: bool, *, env_name: str) -> bool:
    """Parse a boolean env value; warn, never silently flip, on garbage.

    Unset/empty yields ``default``; 1/true/yes/on and 0/false/no/off parse
    case-insensitively, anything else warns and returns ``default``.
    """
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    defer_warning(
        __name__,
        "invalid_bool_env for %s (using default %r)",
        env_name,
        default,
        extra={"env_name": env_name, "env_value": redacted_marker(), "fallback": default},
    )
    return default


def parse_bool_env(name: str, default: bool = False) -> bool:
    """Read an env var as a bool through the one chokepoint that says what "on" means."""
    return parse_bool_value(os.environ.get(name), default, env_name=name)


class EnvDecisionMemo:
    """One memoized escape-hatch env read, shared by every twin (#621).

    The raw env value is the cache key: unchanged value skips the parse, and an
    enabled decision warns once per distinct value, not per call.
    """

    def __init__(
        self,
        env_name: str,
        *,
        default: bool,
        logger_name: str,
        warning: str,
    ) -> None:
        self._env_name = env_name
        self._default = default
        self._logger_name = logger_name
        self._warning = warning
        self._decision: tuple[str | None, bool] | None = None

    @property
    def env_name(self) -> str:
        """The knob this decision reads; callers derive their wire name from it."""
        return self._env_name

    def decide(self) -> bool:
        raw = os.environ.get(self._env_name)
        cached = self._decision
        if cached is not None and cached[0] == raw:
            return cached[1]
        decision = parse_bool_value(raw, self._default, env_name=self._env_name)
        self._decision = (raw, decision)
        if decision:
            defer_warning(
                self._logger_name,
                self._warning,
                redacted_marker(),
                extra={"env_name": self._env_name, "env_value": redacted_marker()},
            )
        return decision

    def reset(self) -> None:
        """Drop the memoized decision (tests that count parse calls)."""
        self._decision = None


#: ``(env name, raw value, default, lo) -> count``: the full decision tuple is the key,
#: so two callers with different defaults or bounds get independent results.
_HATCH_COUNTS: dict[tuple[str, str | None, int, int], int] = {}


def _reset_hatch_counts() -> None:
    """Drop the memoized hatch counts (the reset family owns them)."""
    _HATCH_COUNTS.clear()


def _has_hatch_counts() -> bool:
    """Whether any hatch count is recorded right now."""
    return bool(_HATCH_COUNTS)


process_state.register(__name__, _reset_hatch_counts, _has_hatch_counts)


def get_env_count(
    name: str,
    default: int,
    *,
    logger_name: str,
    warning: str,
    lo: int = 0,
) -> int:
    """Read a numeric hatch knob, memoized on its full decision tuple; warn once when enabled.

    ``EnvDecisionMemo``'s numeric twin (a count cannot ride the bool door, where
    ``2`` reads as off); keyed on ``(name, raw, default, lo)`` so defaults differ.
    """
    raw = os.environ.get(name)
    key = (name, raw, default, lo)
    cached = _HATCH_COUNTS.get(key)
    if cached is not None:
        return cached
    count = get_env_int(name, default, lo=lo)
    _HATCH_COUNTS[key] = count
    if count > lo:
        defer_warning(
            logger_name,
            warning,
            name,
            redacted_marker(),
            extra={"env_name": name, "env_value": redacted_marker()},
        )
    return count


def _clamp(value, lo, hi):
    """Bound ``value`` to ``[lo, hi]`` when the bounds are provided."""
    if lo is not None and value < lo:
        return lo
    if hi is not None and value > hi:
        return hi
    return value


def _finite_or_none(value: float) -> float | None:
    """A finite float, or None when the parsed value cannot be honored."""
    return value if math.isfinite(value) else None


def in_range[T: (int, float)](lo: T, hi: T) -> Callable[[T], T | None]:
    """Refuse a value outside ``[lo, hi]`` instead of clamping it: for a value
    that is part of a contract, silently adjusting is unobservable. Fed to
    ``validate=`` it warns and yields the fallback, visible at startup.
    """

    def within(value: T) -> T | None:
        return value if lo <= value <= hi else None

    return within


def _warn_invalid_default(name: str, error: object, fallback: int | float) -> None:
    defer_warning(
        __name__, "invalid_env_default", extra={"env_name": name, "fallback": fallback, "error": str(error)}
    )


def _as_int_default(value, *, name) -> int:
    """Coerce a caller-supplied default to a finite int; never raise.

    Absorbs anything un-coercible (None, "abc", inf, nan) so later arithmetic
    like ``limit // default`` cannot crash or blow up a repetition.
    """
    try:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(value)
        return int(value)
    except (TypeError, ValueError, OverflowError) as error:
        _warn_invalid_default(name, error, 0)
        return 0


def _as_float_default(value, *, name) -> float:
    """Coerce a caller-supplied default to a finite float; never raise."""
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        _warn_invalid_default(name, error, 0.0)
        return 0.0
    if not math.isfinite(result):
        defer_warning(__name__, "non_finite_env_default", extra={"env_name": name, "fallback": 0.0})
        return 0.0
    return result


def _mapping_number[T: (int, float)](
    mapping: Mapping[str, str],
    name: str,
    fallback: T,
    *,
    parse: Callable[[str], T],
    invalid_event: str,
    validate: Callable[[T], T | None] | None = None,
    validate_event: str | None = None,
    lo: T | None = None,
    hi: T | None = None,
) -> T:
    """The one never-raise numeric read shared by the int and float faces.

    The two readers differ only in the parse callable, the warning event, and the
    float-only finiteness check; restating the body per type is how they drifted.
    """
    raw = mapping.get(name)
    if raw is None:
        return fallback
    try:
        value = parse(str(raw).strip())
    except (TypeError, ValueError, OverflowError):
        defer_warning(
            __name__,
            invalid_event,
            extra={"env_name": name, "env_value": redacted_marker(), "fallback": fallback},
        )
        return fallback
    if validate is not None and validate_event is not None:
        checked = validate(value)
        if checked is None:
            defer_warning(
                __name__,
                validate_event,
                extra={
                    "env_name": name,
                    "env_value": redacted_marker(),
                    "env_range": (lo, hi),
                    "fallback": fallback,
                },
            )
            return fallback
        value = checked
    return _clamp(value, lo, hi)


def get_mapping_int(
    mapping: Mapping[str, str],
    name: str,
    # settings mapping or environment string, so a number, a string, or nothing. Coercion
    # stays total, so a wrongly-typed default is absorbed rather than raised.
    default: int | float | str | None,
    *,
    lo: int | None = None,
    hi: int | None = None,
    validate: Callable[[int], int | None] | None = None,
    validate_event: str | None = None,
) -> int:
    """Read an integer from a mapping or environment; never crash, always an int.
    An unparseable value, non-numeric default, or out-of-range one all fall back
    with a warning, clamped to ``[lo, hi]`` so a ``str`` cannot leak downstream.
    """
    return _mapping_number(
        mapping,
        name,
        _clamp(_as_int_default(default, name=name), lo, hi),
        parse=int,
        invalid_event="invalid_int_env",
        lo=lo,
        hi=hi,
        validate=validate,
        validate_event=validate_event,
    )


def get_mapping_float(
    mapping: Mapping[str, str],
    name: str,
    # The same real set as the int face, for the same reason.
    default: int | float | str | None,
    *,
    lo: float | None = None,
    hi: float | None = None,
) -> float:
    """Read a float from a mapping, or from the environment; never crash, always finite.

    Non-finite values from both the default and the environment are refused:
    ``float("inf")`` parses cleanly but ``int(limit * inf)`` overflows at import.
    """
    return _mapping_number(
        mapping,
        name,
        _clamp(_as_float_default(default, name=name), lo, hi),
        parse=float,
        invalid_event="invalid_float_env",
        validate=_finite_or_none,
        validate_event="non_finite_float_env",
        lo=lo,
        hi=hi,
    )


# The env faces are the mapping faces bound to this process's environment, not a
# second copy of their signatures; `get_env_int.__doc__` is the mapping face's.
get_env_int = partial(get_mapping_int, os.environ)
get_env_float = partial(get_mapping_float, os.environ)


def set_env_int(name: str, value: int) -> None:
    """Publish a resolved knob to the process environment, recording its name.

    The integer write face: env is the only channel a forked worker re-reads, so the census
    of unknown names reads ``config.published_env`` instead of a hand-typed exclusion list.
    """
    os.environ[name] = str(value)
    record_published(name)


def set_env_text(name: str, value: str) -> None:
    """Publish a resolved text knob to the process environment, recording its name.

    The text twin of ``set_env_int``: a forked worker re-reads env, so the flag the
    entry point resolved is the value the served app sees.
    """
    os.environ[name] = value
    record_published(name)


def get_env_text(name: str) -> str | None:
    """Read a knob exactly as the operator wrote it, for a decision keyed on that text.

    The settings home owns the env read, so a caller memoizing on the raw value asks here.
    """
    return os.environ.get(name)


__all__ = [
    "EnvDecisionMemo",
    "get_env_count",
    "get_env_float",
    "get_env_int",
    "get_env_text",
    "get_mapping_float",
    "get_mapping_int",
    "in_range",
    "parse_bool_env",
    "parse_bool_value",
    "set_env_int",
    "set_env_text",
]
