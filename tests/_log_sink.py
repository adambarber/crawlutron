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


@contextlib.contextmanager
def service_json_sink(log_file: Path) -> Generator[Path, None, None]:
    """Attach service logging to ``log_file``; root handlers restore on exit."""
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    root.handlers[:] = []
    try:
        configure_service_logging(service_name="crawlutron", log_level="info", log_file_path=str(log_file))
        yield log_file
    finally:
        for handler in root.handlers:
            with contextlib.suppress(Exception):
                handler.close()
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def records(log_file: Path) -> list[dict[str, object]]:
    """Every JSON record written to ``log_file``, in order."""
    lines = [line for line in log_file.read_text().splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def last_record(log_file: Path) -> dict[str, object]:
    """The last complete JSON record written to ``log_file``."""
    parsed = records(log_file)
    assert parsed, "no record reached the JSONL sink"
    return parsed[-1]


def records_for(log_file: Path, message: str) -> list[dict[str, object]]:
    """Every rendered record whose message starts with ``message``, in order."""
    return [record for record in records(log_file) if str(record.get("message", "")).startswith(message)]
