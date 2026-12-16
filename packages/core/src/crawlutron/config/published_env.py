"""The knob names this process published into its own environment (#2275).

``config.env.set_env_int`` and ``config.env.set_env_text`` record every name they write, so the
settings census excludes a name the process itself created without a hand-typed list.
"""

from __future__ import annotations

from crawlutron.runtime import process_state

_PUBLISHED: set[str] = set()


def record_published(name: str) -> None:
    """Record one knob name this process wrote into its own environment."""
    _PUBLISHED.add(name)


def published_env_names() -> frozenset[str]:
    """Every knob name this process published itself, so no reader calls it unknown."""
    return frozenset(_PUBLISHED)


def _reset_published() -> None:
    """Drop the published-name record."""
    _PUBLISHED.clear()


def _has_published() -> bool:
    """Whether any published name is recorded right now."""
    return bool(_PUBLISHED)


process_state.register(__name__, _reset_published, _has_published)

__all__ = ["published_env_names", "record_published"]
