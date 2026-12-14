"""The bounded zlib-inflate door for PDF stream bodies, and the codec-damage vocabulary office reuses.

The cap check runs between fixed-size slices, so the allocation a refusal
protects is never the whole expansion.
"""

from __future__ import annotations

import zlib

from crawlutron_extract.limits import ExtractLimits

__all__ = ["PdfInflatedRefused", "ZLIB_DAMAGE_ERRORS", "inflate_bounded"]

#: Largest slice one inflate step may materialize; the cap check runs between slices.
_INFLATE_CHUNK = 65536

#: The codec's damage types, an extensible point shared with the zip member reader.
ZLIB_DAMAGE_ERRORS: tuple[type[Exception], ...] = (zlib.error,)

#: The named refusal extract_pdf turns into a quality flag.
_INFLATED_EXCEEDS_CAP_FLAG = "pdf_inflated_exceeds_cumulative_cap"


class PdfInflatedRefused(Exception):
    """Internal signal: a PDF stream exceeded its inflated-byte cap."""


def inflate_bounded(body: bytes, limits: ExtractLimits, budget: dict[str, int]) -> str | None:
    """zlib-decompress a stream body, bounded by the slice size and the cumulative cap.

    Falls back to raw text for non-zlib bodies. Raises PdfInflatedRefused when
    decompressed output would exceed the remaining cumulative budget.
    """
    try:
        decompressor = zlib.decompressobj()
        remaining = limits.max_pdf_inflated_bytes - budget["used"]
        pieces: list[bytes] = []
        used = 0
        data = body
        while data:
            chunk = decompressor.decompress(data, min(_INFLATE_CHUNK, remaining - used + 1))
            used += len(chunk)
            if used > remaining:
                raise PdfInflatedRefused(_INFLATED_EXCEEDS_CAP_FLAG)
            pieces.append(chunk)
            data = b"" if decompressor.eof else decompressor.unconsumed_tail
        decompressed = b"".join(pieces)
        budget["used"] += len(decompressed)
        return decompressed.decode("utf-8", errors="replace")
    except PdfInflatedRefused:
        raise
    except Exception:
        return body.decode("utf-8", errors="replace")
