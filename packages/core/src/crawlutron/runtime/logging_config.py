"""Standalone JSON-structured logging for the service: one call surface,
``configure_service_logging``, which every entry point wires the same way and
deployments can swap for a richer implementation in their own integration.
"""

from __future__ import annotations

import logging
import logging.handlers
import math
import os
import sys
import traceback
from datetime import UTC, datetime

from crawlutron.console import diagnostic_text
from crawlutron.safety.json_safe import dump_json, json_default
from crawlutron.vocabulary.log_levels import sink_level
from safe_url.secret_name_opinion import NameSink, is_secret_name
from safe_url.url_redaction import redacted_marker

_RESERVED_LOGRECORD_ATTRS = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "message",
    "asctime",
}

# Extras are walked under one bound, a sixteenth of the interpreter's recursion
# budget, so a hostile chain cannot exhaust the stack the encoder also needs.
_MAX_EXTRA_DEPTH = max(4, sys.getrecursionlimit() // 16)
_JSON_PRIMITIVES = (bool, float, int, type(None))
_CYCLE_MARKER = "<cycle>"
_NONFINITE_MARKER = "<non-finite>"
_DEPTH_MARKER = "<depth-limit>"
_UNRENDERABLE = "<unrenderable>"

#: The extra key every failure sink puts its redacted traceback under (#1995).
TRACEBACK = "traceback"


def _credential_named(key: object) -> bool:
    """Whether an extra's key names a credential by the shared opinion.

    Segment-exact: ``tokenizer`` and ``monkey`` stay data, and only names are judged.
    """
    return isinstance(key, str) and is_secret_name(key, sink=NameSink.CALLER_VISIBLE)


def redact_traceback(exc: BaseException) -> str:
    """One exception's formatted traceback with every line through the URL door.

    A sink ships this STRING extra instead of ``exc_info``: the tuple is what a
    non-project handler renders verbatim, so the credential must never be in it.
    """
    text = "".join(traceback.format_exception(exc))
    return "\n".join(diagnostic_text(line) for line in text.split("\n"))


def _redact_extra(value: object, depth: int, seen: frozenset[int]) -> object:
    """Redact one extra value: strings at the URL door, containers walked with a bound.

    Identity tracking turns a cycle into a marker; the depth cap stops a long chain.
    A value the shared serializer cannot render becomes ``<unrenderable>``, never a crash.
    """
    if isinstance(value, str):
        return diagnostic_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return _NONFINITE_MARKER
    if isinstance(value, _JSON_PRIMITIVES):
        return value
    if depth <= 0:
        return _DEPTH_MARKER
    if isinstance(value, dict):
        if id(value) in seen:
            return _CYCLE_MARKER
        inner = seen | {id(value)}
        return {
            key: redacted_marker() if _credential_named(key) else _redact_extra(item, depth - 1, inner)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        if id(value) in seen:
            return _CYCLE_MARKER
        inner = seen | {id(value)}
        return [_redact_extra(item, depth - 1, inner) for item in value]
    if isinstance(value, BaseException):
        # The log door reports what happened, so the text is kept; the wire door in
        # ``json_default`` publishes the type alone, and this is the one door that reads it.
        return diagnostic_text(f"{type(value).__name__}: {value}")
    try:
        rendered = json_default(value)
    except Exception:
        return _UNRENDERABLE
    return _redact_extra(rendered, depth - 1, seen)


class _JsonFormatter(logging.Formatter):
    """Emit each record as a single-line JSON object, keeping the ``service`` field
    and any ``extra`` kwargs so the structured fields reach downstream tooling.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": diagnostic_text(record.getMessage()),
        }
        if record.exc_info:
            # The same URL door the rest of the codebase logs through, applied per line
            # so traceback structure (file:line, exception type) survives.
            payload["exception"] = "\n".join(
                diagnostic_text(line) for line in self.formatException(record.exc_info).split("\n")
            )
        # Extras reach the one chokepoint below, never a per-extra probe.
        for key, value in record.__dict__.items():
            if key in _RESERVED_LOGRECORD_ATTRS or key.startswith("_"):
                continue
            payload[key] = (
                redacted_marker()
                if _credential_named(key)
                else _redact_extra(value, _MAX_EXTRA_DEPTH, frozenset())
            )
        return dump_json(payload, ensure_ascii=False)


class _ServiceFieldFilter(logging.Filter):
    """Stamp the service name onto records that did not already carry one, attached
    to the root handlers so a record from any namespace carries the ``service``
    field the JSON formatter reports.
    """

    def __init__(self, service_name: str) -> None:
        super().__init__()
        self._service_name = service_name

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "service"):
            record.service = self._service_name
        return True


# duplicate JSON handlers on top of existing ones.
_BC_OWNED_HANDLER = "_bc_service_handler"


def configure_service_logging(
    *,
    service_name: str,
    log_level: str = "info",
    log_file_path: str | None = None,
    log_file_max_bytes: int = 10 * 1024 * 1024,
    log_file_backup_count: int = 3,
) -> logging.Logger:
    """Configure JSON line output for the whole service.

    Handlers attach to the root logger so every namespace reaches them; the
    returned service-named logger is kept for callers, level mirrored.
    """
    level = sink_level(log_level)
    logger = logging.getLogger(service_name)
    logger.setLevel(level)
    root = logging.getLogger()
    root.setLevel(level)
    # The stream sink is installed once only: uvicorn's --log-config may already have
    # attached a JSON handler at process start using the same formatter.
    if not any(
        isinstance(handler, logging.StreamHandler)
        and not isinstance(handler, logging.handlers.RotatingFileHandler)
        and isinstance(handler.formatter, _JsonFormatter)
        for handler in root.handlers
    ):
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(_JsonFormatter())
        stream_handler.addFilter(_ServiceFieldFilter(service_name))
        setattr(stream_handler, _BC_OWNED_HANDLER, True)
        root.addHandler(stream_handler)
    if log_file_path and not any(
        isinstance(handler, logging.handlers.RotatingFileHandler) for handler in root.handlers
    ):
        os.makedirs(os.path.dirname(log_file_path) or ".", exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_file_path,
            maxBytes=log_file_max_bytes,
            backupCount=log_file_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(_JsonFormatter())
        file_handler.addFilter(_ServiceFieldFilter(service_name))
        setattr(file_handler, _BC_OWNED_HANDLER, True)
        root.addHandler(file_handler)
    return logger


def failure_extra(exc: BaseException, **fields: object) -> dict[str, object]:
    """A failure record's extras: the caller's own fields plus the redacted traceback.

    A site that names the watch, job or route a record is about passes those fields here
    rather than building a dict inline; ``redact_traceback`` stays the string door.
    """
    return {**fields, TRACEBACK: redact_traceback(exc)}


__all__ = [
    "TRACEBACK",
    "configure_service_logging",
    "failure_extra",
    "redact_traceback",
]
