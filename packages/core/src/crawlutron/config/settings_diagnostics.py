"""Deferred settings diagnostics captured before a service log sink exists."""

from __future__ import annotations

import logging
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple


class DeferredDiagnostic(NamedTuple):
    """One captured warning record replayed after the service log sink is configured."""

    logger_name: str
    level: int
    message: str
    extra: tuple[tuple[str, object], ...]


_CAPTURE: ContextVar[list[DeferredDiagnostic] | None] = ContextVar(
    "crawlutron_settings_diagnostics", default=None
)


@contextmanager
def capture_diagnostics() -> Generator[list[DeferredDiagnostic], None, None]:
    """Capture configuration warnings instead of emitting them before the sink exists."""
    captured: list[DeferredDiagnostic] = []
    token = _CAPTURE.set(captured)
    try:
        yield captured
    finally:
        _CAPTURE.reset(token)


def warning(
    logger_name: str,
    message: str,
    *args: object,
    extra: Mapping[str, object] | None = None,
) -> None:
    """Log one warning, or defer it while configuration parsing is capturing diagnostics."""
    captured = _CAPTURE.get()
    if captured is None:
        logging.getLogger(logger_name).warning(message, *args, extra=extra)
        return
    rendered = message % args if args else message
    captured.append(DeferredDiagnostic(logger_name, logging.WARNING, rendered, tuple((extra or {}).items())))
