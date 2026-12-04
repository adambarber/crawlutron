"""A log record's EMITTED payload: message plus the app's extra fields.

Logging's own bookkeeping (pathname, filename) is never emitted, and a checkout
path may hold a vocabulary word, so a leak scan reads the payload.
"""

from __future__ import annotations

import logging

_BOOKKEEPING = frozenset(logging.LogRecord("probe", 0, "", 0, "", None, None).__dict__)


def emitted(record: logging.LogRecord) -> str:
    """The record's message and extra fields, with logging's bookkeeping removed."""
    extra = {key: value for key, value in record.__dict__.items() if key not in _BOOKKEEPING}
    return f"{record.getMessage()} {extra}"
