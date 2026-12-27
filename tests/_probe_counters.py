"""Timing-free trace work ledger: count safe-url Python line events; test frames untraced.

140*length+2048 bound (~1.2x measured 70-115 events/char) plus the 3*single growth check.
"""

from __future__ import annotations

import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Protocol, SupportsIndex

import safe_url

__all__ = ["ProbedPath", "ProbedText", "WorkLedger", "assert_linear_work", "trace_work"]


def _safe_url_package_root() -> str:
    """Traced safe-url root: the real imported module's directory, staged-safe."""
    return str(Path(safe_url.__file__).resolve().parent)


# Resolved once at import: the tracer runs on every frame event, so re-deriving
# the root per frame would pay a filesystem resolve for every frame (P1, #2509).
_SAFE_URL_ROOT = _safe_url_package_root()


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
        return tracer

    previous = sys.gettrace()
    sys.settrace(tracer)
    try:
        yield ledger
    finally:
        sys.settrace(previous)


def assert_linear_work(single: int, doubled: int, length: int, *, slack: int = 64) -> None:
    """Assert one observed double-n run grows, stays linear, and respects the absolute bound."""
    assert single > 0, "instrumentation observed no work"
    assert doubled >= single, f"doubled run shrank: {single} -> {doubled}"
    assert doubled <= 3 * single + slack, f"doubled run grew superlinearly: {single} -> {doubled}"
    assert doubled <= 140 * length + 2048, (
        f"doubled run exceeded the absolute linear bound: {doubled} on {length}"
    )
