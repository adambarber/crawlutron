"""The log level names this service honours, and the spelling its consumers accept.

``consumer_log_level`` translates an alias into the name uvicorn's table holds (#2275).
"""

from __future__ import annotations

import logging
from typing import Final

#: Ascending severity, then the stdlib spellings an operator may already have in a deployment.
HONOURED_LOG_LEVELS: Final[tuple[str, ...]] = (
    "debug",
    "info",
    "warning",
    "warn",
    "error",
    "critical",
    "fatal",
)

#: Honoured name -> the spelling uvicorn's ``LOG_LEVELS`` table holds; every honoured name
#: appears here, so a new level without a translation reds the consumer gate.
_CONSUMER_SPELLINGS: Final[dict[str, str]] = {
    "debug": "debug",
    "info": "info",
    "warning": "warning",
    "warn": "warning",
    "error": "error",
    "critical": "critical",
    "fatal": "critical",
}


def consumer_log_level(name: str) -> str:
    """The spelling this process's log consumer accepts; anything else resolves to ``info``."""
    return _CONSUMER_SPELLINGS.get(name.strip().lower(), "info")


def sink_level(name: str) -> int:
    """The stdlib level for an honoured name; an unrecognised name resolves to INFO."""
    return int(getattr(logging, consumer_log_level(name).upper()))
