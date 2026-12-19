"""Timing-free probe counters: a wall-clock bound measures the host, these measure work.
``ProbedPath`` records the span each ``find`` scans; ``ProbedText`` adds every character
and slice read, so a bound on the counter is a statement about the algorithm.
"""

from __future__ import annotations

from typing import SupportsIndex

__all__ = ["ProbedPath", "ProbedText", "assert_linear_work"]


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


def assert_linear_work(single: int, doubled: int, length: int, *, slack: int = 64) -> None:
    """Assert one probed double-n run is observed and stays linear against its single."""
    assert single > 0, "instrumentation observed no work"
    assert doubled <= 3 * single + slack
    assert doubled <= 20 * length + slack
