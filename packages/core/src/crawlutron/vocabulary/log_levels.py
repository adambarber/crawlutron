"""The log levels the sink honours, accepted from ``CRAWLUTRON_LOG_LEVEL``.

One home: the parser refuses anything else (#2275), and the sink resolves a member.
"""

from __future__ import annotations

import logging
from typing import Final

#: Ascending severity. A name outside this tuple is refused at parse, never
#: silently downgraded to INFO by the sink.
HONOURED_LOG_LEVELS: Final[tuple[str, ...]] = ("debug", "info", "warning", "error", "critical")


def sink_level(name: str) -> int:
    """The stdlib logging level for an honoured name, or INFO for anything else."""
    honoured = name.strip().lower()
    if honoured not in HONOURED_LOG_LEVELS:
        return logging.INFO
    return int(getattr(logging, honoured.upper()))
