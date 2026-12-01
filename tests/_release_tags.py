"""The release tag vocabulary, derived from the roster rather than hand-listed."""

from __future__ import annotations

from scripts.release._common import roster


def release_tag_patterns() -> tuple[str, ...]:
    """One ``<name>-v*`` pattern per roster entry, plus the root ``v*`` alias.

    The root package publishes under both ``crawlutron-v*`` and the historical ``v*``;
    every member publishes only under its own component tag.
    """
    patterns = [f"{entry['name']}-v*" for entry in roster()]
    return ("v*", *patterns)


def undeclared_tag_patterns(declared: object) -> list[str]:
    """Patterns the roster needs that ``declared`` does not carry, or ``[]`` when complete.

    Read as a set: the workflow's order is cosmetic, its completeness is not.
    """
    found = {str(item) for item in declared} if isinstance(declared, (list, tuple, set)) else set()
    return sorted(set(release_tag_patterns()) - found)


def unexpected_tag_patterns(declared: object) -> list[str]:
    """Patterns in ``declared`` that no roster entry publishes, or ``[]``.

    A stale pattern fires the release workflow on a tag nothing publishes, which reads
    as a green run that shipped nothing.
    """
    found = {str(item) for item in declared} if isinstance(declared, (list, tuple, set)) else set()
    return sorted(found - set(release_tag_patterns()))
