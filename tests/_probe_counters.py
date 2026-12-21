"""Timing-free trace work ledger: count safe-url Python line events; test frames untraced.

The absolute 64*length+1024 bound derives from the measured linear envelope (max ~37
events/char across the matrix); the 3*single ratio catches any quadratic derivative.
"""

from __future__ import annotations

import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from types import FrameType
from typing import Protocol, cast

from tests.chokepoint_paths import REPO_ROOT

__all__ = ["WorkLedger", "assert_linear_work", "trace_work"]

_SAFE_URL_ROOT = str(REPO_ROOT / "packages" / "safe-url" / "src" / "safe_url")


class _Tracer(Protocol):
    def __call__(self, frame: FrameType, event: str, arg: object) -> _Tracer | None: ...


@dataclass
class WorkLedger:
    """Executed line events observed inside the safe-url package frames."""

    events: int = 0


@contextmanager
def trace_work() -> Generator[WorkLedger, None, None]:
    """Count safe-url line events while the wrapped calls run; test frames stay untraced."""
    ledger = WorkLedger()

    def tracer(frame: FrameType, event: str, _arg: object) -> _Tracer | None:
        if not frame.f_code.co_filename.startswith(_SAFE_URL_ROOT):
            return None
        if event == "line":
            ledger.events += 1
        return cast("_Tracer", tracer)

    previous = sys.gettrace()
    sys.settrace(cast("_Tracer", tracer))
    try:
        yield ledger
    finally:
        sys.settrace(previous)


def assert_linear_work(single: int, doubled: int, length: int, *, slack: int = 64) -> None:
    """Assert one observed double-n run grows, stays linear, and respects the absolute bound."""
    assert single > 0, "instrumentation observed no work"
    assert doubled >= single, f"doubled run shrank: {single} -> {doubled}"
    assert doubled <= 3 * single + slack, f"doubled run grew superlinearly: {single} -> {doubled}"
    assert doubled <= 64 * length + 1024, (
        f"doubled run exceeded the absolute linear bound: {doubled} on {length}"
    )
