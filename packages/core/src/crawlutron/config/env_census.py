"""The environment census: name every ``CRAWLUTRON_*`` knob this process cannot honour.

Every console-script entry point runs it before it serves, and it never raises (#2275).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

from crawlutron.config.env_reader_keys import ENV_KEY_PREFIX, RECOGNIZED_ENV_NAMES
from crawlutron.config.published_env import published_env_names
from crawlutron.runtime import process_state

__all__ = ["warn_unknown_env_names"]

_LOGGER = logging.getLogger(__name__)

#: Names already reported in this process: the entry point and the settings door both ask.
_REPORTED: set[str] = set()


def _reset_reported() -> None:
    """Drop the reported-name record, so the next boot reports afresh."""
    _REPORTED.clear()


def _has_reported() -> bool:
    """Whether this process has already reported a name."""
    return bool(_REPORTED)


process_state.register(__name__, _reset_reported, _has_reported)


def warn_unknown_env_names(
    environ: Mapping[str, str] | None = None,
    *,
    report: bool = True,
    names: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    """Warn once per unhonoured knob and return the names reported.

    A blank value is a passthrough, not a typo; each name is named once per process.
    """
    source = os.environ if environ is None else environ
    known = RECOGNIZED_ENV_NAMES | published_env_names()
    unknown = (
        names
        if names is not None
        else tuple(
            sorted(
                name
                for name, value in source.items()
                if name.startswith(ENV_KEY_PREFIX) and name not in known and value.strip()
            )
        )
    )
    if not report:
        return unknown
    for name in unknown:
        if name in _REPORTED:
            continue
        _REPORTED.add(name)
        _LOGGER.warning(
            "unknown_env_key for %s: no reader consumes it, so the value is ignored",
            name,
            extra={"env_name": name},
        )
    return unknown
