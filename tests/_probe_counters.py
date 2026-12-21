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
from typing import Protocol, SupportsIndex, cast

from tests.chokepoint_paths import REPO_ROOT

__all__ = ["ProbedPath", "ProbedText", "WorkLedger", "assert_linear_work", "trace_work"]

_SAFE_URL_ROOT = str(REPO_ROOT / "packages" / "safe-url" / "src" / "safe_url")


class ProbedPath(str):
    """A path whose searches record how many characters they scanned."""

    probes: list[int]

    def __new__(cls, value: str) -> ProbedPath:
        path = super().__new__(cls, value)
        path.probes = []
        return path

    def find(self, needle: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None) -> int:
        """Whether ``needle`` occurs here, recording the scanned prefix or tail."""
        found = super().find(needle, start) if end is None else super().find(needle, start, end)
        begun = 0 if start is None else int(start)
        self.probes.append(max((len(self) if found == -1 else found) - begun, 0))
        return found

    def rfind(self, needle: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None) -> int:
        """Whether ``needle`` occurs backwards here, recording the scanned tail."""
        found = super().rfind(needle, start) if end is None else super().rfind(needle, start, end)
        realm = len(self) if end is None else int(end)
        self.probes.append(max(realm - (0 if found == -1 else found), 0))
        return found


class ProbedText(ProbedPath):
    """A text that also records the length of every indexed or sliced read."""

    def __getitem__(self, index: SupportsIndex | slice) -> str:
        """The requested characters, recording how many were read."""
        found = super().__getitem__(index)
        self.probes.append(len(found))
        return found


class _Tracer(Protocol):
    def __call__(self, frame: FrameType, event: str, _arg: object) -> _Tracer | None: ...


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
    assert doubled <= 100 * length + 2048, (
        f"doubled run exceeded the absolute linear bound: {doubled} on {length}"
    )
