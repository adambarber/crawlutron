"""The log level names the service honours, accepted from ``CRAWLUTRON_LOG_LEVEL``.

One home: the settings parse reads this set and falls back for anything else (#2275).
"""

from __future__ import annotations

import logging
from typing import Final

#: Ascending severity, then the stdlib spellings an operator may already use in a deployment.
HONOURED_LOG_LEVELS: Final[tuple[str, ...]] = (
    "debug",
    "info",
    "warning",
    "warn",
    "error",
    "critical",
    "fatal",
)


def sink_level(name: str) -> int:
    """The stdlib level for an honoured name; an unrecognised name resolves to INFO."""
    honoured = name.strip().lower()
    if honoured not in HONOURED_LOG_LEVELS:
        return logging.INFO
    return int(getattr(logging, honoured.upper()))
