"""The one service-sink harness: attach the real JSONL sink into a temp path.

Sink pins render through ``configure_service_logging`` so they observe the line the
deployment writes, not the ``LogRecord`` a capturing handler happens to see.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Generator
from pathlib import Path

from crawlutron.runtime.logging_config import configure_service_logging


class RecordingHandler(logging.Handler):
    """A private record sink: captures raw records before any formatter runs."""

    def __init__(self, level: int = logging.NOTSET) -> None:
        super().__init__(level)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextlib.contextmanager
def _root_restored() -> Generator[None, None, None]:
    """Clear the root logger, restoring handlers and level on exit."""
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    root.handlers[:] = []
    try:
        yield
    finally:
        for handler in root.handlers:
            with contextlib.suppress(Exception):
                handler.close()
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


@contextlib.contextmanager
def bare_root_logging() -> Generator[None, None, None]:
    """A bare root logger with no handlers, restored on exit."""
    with _root_restored():
        yield


@contextlib.contextmanager
def service_json_sink(log_file: Path) -> Generator[Path, None, None]:
    """Attach service logging to ``log_file``; root handlers restore on exit."""
    with _root_restored():
        configure_service_logging(service_name="crawlutron", log_level="info", log_file_path=str(log_file))
        yield log_file


def sink_text(log_file: Path) -> str:
    """The whole JSONL body, for assertions that a value appears nowhere in it."""
    return log_file.read_text()


def records(log_file: Path) -> list[dict[str, object]]:
    """Every JSON record written to ``log_file``, in order."""
    lines = [line for line in sink_text(log_file).splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def last_record(log_file: Path) -> dict[str, object]:
    """The last complete JSON record written to ``log_file``."""
    parsed = records(log_file)
    assert parsed, "no record reached the JSONL sink"
    return parsed[-1]


#: A hostile log-field value and its door-escaped form: CR/LF, ANSI, NUL.
HOSTILE_FIELD = "job\r\nINJECTED ERROR\x1b[31m\x00tail"
ESCAPED_FIELD = "job\\r\\nINJECTED ERROR\\x1b[31m\\x00tail"
