"""Output rendering: print service bytes faithfully through one door."""

from __future__ import annotations

import os
import sys
from typing import IO, Protocol

from crawlutron.console import redacted_text
from crawlutron.safety.json_safe import ParseRefused, dump_json, parse_stored_json
from crawlutron.service.error_rendering import mask_urls_for_display

from .client import CrawlClientError
from .contract import ContractMismatch
from .exits import (
    _EXIT_NO_BYTE_SINK,
    EXIT_PROTOCOL,
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SIGINT,
    EXIT_USAGE,
)

__all__ = [
    "client_failure_exit",
    "echo_status",
    "parse_body",
    "redacted_line",
    "report_bufferless_sink",
    "report_line",
    "write_bytes",
]


class _TextSink(Protocol):
    """A text stream the door can write to: flush, plus a byte buffer or descriptor."""

    def flush(self) -> None: ...

    def write(self, text: str, /) -> int: ...

    def fileno(self) -> int: ...


class _BufferlessSinkError(RuntimeError):
    """A sink can carry neither service bytes nor escaped diagnostic text."""


def _framed(payload: bytes) -> bytes:
    """``payload`` ending in exactly one newline; empty stays empty, never stripped.

    A payload already ending in newline bytes is preserved as-is, so a doubled
    newline coming from the service survives unchanged.
    """
    if not payload or payload.endswith(b"\n"):
        return payload
    return payload + b"\n"


def _as_output(body: bytes, output: str, pretty: bool) -> bytes:
    """The body for ``output``: only ``json --pretty`` re-indents, else verbatim."""
    if output != "json" or not pretty:
        return body
    try:
        return dump_json(parse_stored_json(body.decode("utf-8")), ensure_ascii=False, indent=2).encode(
            "utf-8"
        )
    except (UnicodeDecodeError, ParseRefused, ValueError):
        return body


def _descriptor(stream: _TextSink) -> int | None:
    """The stream's file descriptor, or ``None`` for a memory-only sink."""
    try:
        return stream.fileno()
    except (OSError, ValueError):
        return None


def _write_fd(descriptor: int, payload: bytes) -> None:
    """Write every byte of ``payload`` to ``descriptor``, tolerating a short write."""
    view = memoryview(payload)
    while view:
        view = view[os.write(descriptor, view) :]


def write_bytes(
    stream: _TextSink,
    payload: bytes,
    *,
    output: str = "json",
    pretty: bool = False,
    diagnostic: bool = False,
) -> None:
    """Write ``payload`` to ``stream`` framed, through one door for bodies and reports.

    Bytes reach the stream's buffer when it has one, so the locale encoder never
    touches them; ``diagnostic=True`` escapes on a memory sink instead of refusing.
    """
    framed = _framed(_as_output(payload, output, pretty))
    if not framed:
        return
    buffer: IO[bytes] | None = getattr(stream, "buffer", None)
    if buffer is not None:
        stream.flush()
        buffer.write(framed)
        buffer.flush()
        return
    descriptor = _descriptor(stream)
    if descriptor is not None:
        stream.flush()
        _write_fd(descriptor, framed)
        return
    if not diagnostic:
        raise _BufferlessSinkError("the output stream has no byte buffer")
    stream.write(mask_urls_for_display(framed.decode("utf-8", "backslashreplace")))
    stream.flush()


def report_line(payload: bytes) -> None:
    """Write one diagnostic line to stderr; a closed stream must not become a traceback."""
    try:
        write_bytes(sys.stderr, payload, diagnostic=True)
    except (OSError, ValueError):
        return


def report_bufferless_sink() -> int:
    """Report a text-only stdout as one line; a traceback would read as a crash."""
    report_line(b"crawlutron: cannot write service bytes: stdout has no byte buffer")
    return _EXIT_NO_BYTE_SINK


def redacted_line(message: str, *, sealed: bool = False) -> bytes:
    """One diagnostic line's bytes, through the shared redaction seam.

    ``sealed`` marks a line its producer already passed through the seam; it is
    emitted as bytes without re-segmenting already-masked pairs or userinfo.
    """
    shown = message if sealed else redacted_text(message)
    return shown.encode("utf-8", errors="backslashreplace")


def echo_status(status_code: int, body: bytes) -> int:
    """Echo one non-200 service body masked to stderr; 4xx is usage, anything else transport."""
    # Caller-visible keeps every control byte; surrogateescape round-trips invalid UTF-8.
    echoed = body.decode("utf-8", errors="surrogateescape")
    report_line(redacted_text(echoed, preserve_controls=True).encode("utf-8", errors="surrogateescape"))
    if 400 <= status_code < 500:
        return EXIT_USAGE
    return EXIT_SERVER_OR_TRANSPORT


def parse_body(body: bytes) -> object | None:
    """The body's parsed JSON value, or None when it does not parse."""
    try:
        return parse_stored_json(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ParseRefused, ValueError):
        return None


def client_failure_exit(exc: ContractMismatch | CrawlClientError | KeyboardInterrupt) -> int:
    """Report one typed client-boundary failure redacted; return its documented exit code."""
    if isinstance(exc, ContractMismatch):
        report_line(redacted_line(f"service contract mismatch: {exc}"))
        return EXIT_PROTOCOL
    if isinstance(exc, CrawlClientError):
        report_line(redacted_line(str(exc)))
        return EXIT_SERVER_OR_TRANSPORT
    return EXIT_SIGINT
