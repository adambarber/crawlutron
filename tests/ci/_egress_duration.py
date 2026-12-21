"""Compose duration grammar for the egress health timing derivation (#2285)."""

from __future__ import annotations

from collections.abc import Callable
from math import inf, isfinite


class DeadlineDerivationError(AssertionError):
    """A compose healthcheck the test clock cannot give two evaluations to."""


_UNIT_SECONDS = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def _duration_component(ch: str, take: Callable[[], str | None], reason: str) -> tuple[float, str | None]:
    """Seconds and any lookahead character for one digit-led compose duration token."""
    if not "0" <= ch <= "9":
        raise DeadlineDerivationError(reason)
    whole_digits = [ch]
    following = take()
    while following is not None and "0" <= following <= "9":
        whole_digits.append(following)
        following = take()
    fraction_digits: list[str] = []
    leftover = None
    if following == ".":
        following = take()
        while following is not None and "0" <= following <= "9":
            fraction_digits.append(following)
            following = take()
        if not fraction_digits:
            raise DeadlineDerivationError(reason)
    unit = following
    if unit in {"n", "u"}:
        if take() != "s":
            raise DeadlineDerivationError(reason)
        unit += "s"
    elif unit == "m":
        second = take()
        if second == "s":
            unit = "ms"
        else:
            leftover = second
    elif unit not in {"s", "h"}:
        raise DeadlineDerivationError(reason)
    number = "".join(whole_digits)
    if fraction_digits:
        number = f"{number}.{''.join(fraction_digits)}"
    try:
        seconds = float(number) * _UNIT_SECONDS[unit]
    except (OverflowError, ValueError):
        seconds = inf
    if not isfinite(seconds):
        raise DeadlineDerivationError(reason)
    return seconds, leftover


def parse_duration(text: str) -> float:
    """Seconds for a compose duration such as ``30s``, ``1m30s`` or ``500ms``."""
    length, index = len(text), 0
    pending: str | None = None
    reason = f"unparsable compose duration {text!r}"

    def take() -> str | None:
        nonlocal index, pending
        if pending is not None:
            ch, pending = pending, None
            return ch
        if index < length:
            ch, index = text[index], index + 1
            return ch
        return None

    total, tokens = 0.0, 0
    while True:
        ch = take()
        if ch is None:
            break
        if ch.isspace():
            if tokens == 0:
                continue
            while (rest := take()) is not None:
                if not rest.isspace():
                    raise DeadlineDerivationError(reason)
            break
        seconds, leftover = _duration_component(ch, take, reason)
        total += seconds
        pending = leftover if leftover is not None else pending
        tokens += 1
    if not tokens or not isfinite(total):
        raise DeadlineDerivationError(reason)
    return total
