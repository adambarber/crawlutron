"""Parse stand-ins shared by the document-extraction bound tests."""

from __future__ import annotations

import threading
from collections.abc import Callable

from crawlutron_extract import Extraction, Quality

#: A slow parse's ceiling: the stub is released by the test, never by a timer.
STUB_CEILING_SECONDS = 5.0


def stalled_parse(
    gate: threading.Event, *, ceiling: float | None = STUB_CEILING_SECONDS
) -> Callable[..., Extraction]:
    """A parse that blocks its worker thread until the test releases it."""

    def parse(*args, **kwargs) -> Extraction:
        gate.wait(ceiling)
        return Extraction(text="late text", quality=Quality.MEDIUM)

    return parse


def fast_parse(text: str) -> Callable[..., Extraction]:
    """A parse that returns at once with ``text``."""

    def parse(*args, **kwargs) -> Extraction:
        return Extraction(text=text, quality=Quality.MEDIUM)

    return parse
