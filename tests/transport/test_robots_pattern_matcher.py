"""Robots pattern -> matcher: how much of a path one match may read (#1608)."""

from __future__ import annotations

from typing import SupportsIndex

from crawlutron.transport.robots import robots_pattern_to_regex


class _ProbedPath(str):
    """A path whose ``find`` calls record how many characters they scanned."""

    probes: list[int]

    def __new__(cls, value: str) -> _ProbedPath:
        path = super().__new__(cls, value)
        path.probes = []
        return path

    def find(self, needle: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None) -> int:
        found = super().find(needle, start) if end is None else super().find(needle, start, end)
        begun = 0 if start is None else int(start)
        self.probes.append(max((len(self) if found == -1 else found) - begun, 0))
        return found


def test_pathological_wildcard_rule_reads_the_path_once():
    """Thirty overlapping wildcards must not re-read the path.

    Old regex backtracking took 8.5s for 30 wildcards x 2000 chars; the linear
    matcher scans each character at most once, so total scanned span is one path.
    """
    pattern = "/*a*" * 30
    matcher = robots_pattern_to_regex("example.com", pattern)
    path = _ProbedPath("/" + "b" * 2000 + "a")

    assert matcher.match(path) is False
    assert path.probes, "the matcher never probed the path: the one-pass bound is vacuous"
    assert sum(path.probes) <= len(path), (
        f"the matcher re-read {sum(path.probes)} characters of a {len(path)}-char path: backtracking"
    )


def test_pathological_pattern_match_parity_with_simple_cases():
    m = robots_pattern_to_regex("example.com", "/*a*")
    assert m.match("/aaa") is True
    assert m.match("/b") is False
    assert m.match("/b/a") is True
    m2 = robots_pattern_to_regex("example.com", "/page$")
    assert m2.match("/page") is True
    assert m2.match("/page/x") is False
    m3 = robots_pattern_to_regex("example.com", "a")
    assert m3.match("abc") is True
    assert m3.match("xabc") is False
    m4 = robots_pattern_to_regex("example.com", "")
    assert m4.match("anything") is True
