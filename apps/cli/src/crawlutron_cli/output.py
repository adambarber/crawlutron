"""Output rendering: print service bytes faithfully through one door."""

from __future__ import annotations

import os
from typing import IO, Protocol

from crawlutron.safety.json_safe import ParseRefused, dump_json, parse_stored_json

__all__ = ["write_bytes"]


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
    stream.write(framed.decode("utf-8", "backslashreplace"))
    stream.flush()
