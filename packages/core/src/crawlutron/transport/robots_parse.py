"""One robots.txt line-scanner and group selector, shared by all parsers: the
family is linear-time (a partition walk, never a regex over attacker text) and
group structure lands here once, as RFC 9309 2.2.1 defines it (#2094).
"""

from __future__ import annotations

import math
from collections.abc import Iterator

from crawlutron.vocabulary.identity import USER_AGENT_TOKEN

#: One robot's consumed directives as ``(key, value)`` pairs.
_Directives = list[tuple[str, str]]

#: One user-agent group: the agents that opened it, then every record inside it.
_Group = tuple[tuple[str, ...], _Directives]

#: The wildcard agent: a group listing it governs every token (#2094).
_WILDCARD = "*"

#: RFC 9309 2.2's only group rules, so only these records can terminate a group (2.2.4).
_RULE_KEYS = frozenset({"allow", "disallow"})


def iter_robots_fields(text: str) -> Iterator[tuple[str, str]]:
    """Yield ``(key, value)`` per meaningful robots line, key case-folded.

    Strips a leading BOM and trailing ``#`` comments, drops blank and colon-less
    lines, and splits at the first colon so values may contain ``:``.
    """
    for raw in text.lstrip("﻿").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        yield key.strip().lower(), value.strip()


def robots_groups(text: str) -> list[_Group]:
    """Every ``(agents, records)`` group, in document order.

    A ``user-agent`` line terminates a group only once that group holds a rule; other records
    (``sitemap``, ``crawl-delay``) MUST NOT terminate one (RFC 9309 2.2.4).
    """
    groups: list[_Group] = []
    agents: list[str] = []
    records: _Directives = []

    def flush() -> None:
        if agents:
            groups.append((tuple(agents), records.copy()))
            agents.clear()
            records.clear()

    for key, value in iter_robots_fields(text):
        if key != "user-agent":
            records.append((key, value))
            continue
        if agents and any(name in _RULE_KEYS for name, _ in records):
            flush()
        elif not agents:
            records.clear()
        agents.append(value.lower())
    flush()
    return groups


def select_robots_values(
    groups: list[_Group], token: str = USER_AGENT_TOKEN, *, keys: tuple[str, ...]
) -> tuple[_Directives | None, _Directives | None]:
    """Return ``(matched, star)``, both merged across every matching group.

    ``robots_groups`` lower-cases every agent and ``token`` is folded here, so a match is
    case-insensitive equality, never a substring (#2094); a mixed group feeds both sides.
    """
    token = token.lower()
    matched: _Directives | None = None
    star: _Directives | None = None
    for agents, records in groups:
        kept = [record for record in records if record[0] in keys]
        if token in agents:
            if matched is None:
                matched = []
            matched.extend(kept)
        if _WILDCARD in agents:
            if star is None:
                star = []
            star.extend(kept)
    return matched, star


def parse_robots_rules(text: str, *, token: str = USER_AGENT_TOKEN) -> list[tuple[bool, str]]:
    """Return ``(is_allow, path)`` pairs for the groups governing this crawler.

    A matched agent group is final even when its only ``Disallow:`` is empty (an
    answer, not an absence); star governs alone when no agent group matches.
    """
    best, star = select_robots_values(robots_groups(text), token, keys=("allow", "disallow"))
    values = best if best is not None else (star or [])
    return [(key == "allow", value) for key, value in values]


def parse_robots_crawl_delay(text: str, *, token: str = USER_AGENT_TOKEN) -> float | None:
    """Seconds from the governing groups' last valid ``Crawl-delay``, else the star groups'.

    An empty value installs no delay; non-numeric, negative and non-finite values are
    dropped, so a hostile file cannot install an unbounded floor.
    """
    best, star = select_robots_values(robots_groups(text), token, keys=("crawl-delay",))

    def _last_valid(values: _Directives | None) -> float | None:
        delay: float | None = None
        for _, raw in values or []:
            try:
                parsed = float(raw)
            except ValueError:
                continue
            if parsed >= 0 and math.isfinite(parsed):
                delay = parsed
        return delay

    if best is not None:
        matched_delay = _last_valid(best)
        if matched_delay is not None:
            return matched_delay
    return _last_valid(star)


def parse_robots_sitemaps(text: str) -> list[str]:
    """All ``Sitemap:`` locations, in document order (grouping is irrelevant)."""
    return [value for key, value in iter_robots_fields(text) if key == "sitemap" and value]


__all__ = [
    "iter_robots_fields",
    "parse_robots_crawl_delay",
    "parse_robots_rules",
    "parse_robots_sitemaps",
    "robots_groups",
    "select_robots_values",
]
