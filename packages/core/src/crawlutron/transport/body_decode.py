"""Owns body decoding, quality scoring, and content metrics.

This module owns turning a bounded response body into text and its lightweight measurements.
It must not fetch, classify pages, or assemble crawl results.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from charset_normalizer.models import CharsetMatches

from crawlutron.models.content_metrics import ContentMetrics

# Declared before the import so the ImportError fallback below is the same type
# as the symbol it stands in for; an unannotated None assignment is a type error.
_charset_from_bytes: Callable[[bytes], CharsetMatches] | None

try:
    from charset_normalizer import from_bytes as _charset_from_bytes
except ImportError:
    _charset_from_bytes = None

_CHARSET_KEY = "charset="


def _declared_charset(content_type: str) -> str | None:
    """Linear case-insensitive scan for the retired ``(?i)charset=([^;]+)`` match."""
    key_len = len(_CHARSET_KEY)
    for index, char in enumerate(content_type):
        if char not in "cC" or content_type[index : index + key_len].casefold() != _CHARSET_KEY:
            continue
        value_start = index + key_len
        if value_start >= len(content_type):
            continue
        value_end = content_type.find(";", value_start)
        if value_end == -1:
            value_end = len(content_type)
        if value_end > value_start:
            return content_type[value_start:value_end]
    return None


def decode_body(body: bytes | bytearray | memoryview, content_type: str | None) -> str:
    """Decode an already-decompressed body to text: declared charset strictly, then
    charset-normalizer, then lossy UTF-8 (avoiding a whole-body replace scan). ``body`` may be
    bytearray/memoryview -- normalize to ``bytes`` here exactly once.
    """
    if not isinstance(body, bytes):
        body = bytes(body)

    charset = "utf-8"
    if content_type:
        declared = _declared_charset(content_type)
        if declared is not None:
            charset = declared.strip()

    # Fast path: strict decode with the declared (or default UTF-8) charset.
    try:
        return body.decode(charset)
    except (UnicodeDecodeError, LookupError):
        pass

    # Fallback to charset-normalizer if the strict decode failed.
    if _charset_from_bytes is not None:
        detected = _charset_from_bytes(body)
        best = detected.best()
        if best is not None and best.encoding:
            return str(best)

    # Final fallback: lossy UTF-8 decode so we always return a string.
    return body.decode("utf-8", errors="replace")


async def decode_body_off_loop(body: bytes | bytearray | memoryview, content_type: str | None) -> str:
    """Decode one already-decompressed body on a worker thread.

    A hostile body declaring utf-8 with one bad byte sends the charset detector over
    the whole body; async callers take this door so that cost never blocks the loop.
    """
    # Unbounded on purpose: the 10 MiB cap measured 0.765 s with the pool capped at
    # 32, and a decode deadline would report a decode stall as an extraction failure.
    return await asyncio.to_thread(decode_body, body, content_type)


def _measured_lengths(text: str | None, html: str | None) -> tuple[int, int, str]:
    """The measured prologue both scorers share: text/html lengths and the
    lowercased html the frameset sniff reads."""
    normalized_html = (html or "").lower()
    return len((text or "").strip()), len((html or "").strip()), normalized_html


def quality_score(
    status: str,
    classification: str,
    text: str | None,
    html: str | None,
    http_status: int | None,
    *,
    content_metrics: ContentMetrics | None = None,
) -> float:
    if status != "success" or classification != "rendered":
        return 0.0
    # Reuse the caller's measured html/text lengths instead of re-stripping; the
    # frameset predicate is deliberately not taken from the metrics dict.
    if content_metrics is not None:
        # Both keys are the producer's core contract; a body that measured
        # nothing falls back to the same strip the None arm does.
        text_length = content_metrics.get("visible_text_length", len((text or "").strip()))
        html_length = content_metrics.get("html_length", len((html or "").strip()))
        normalized_html = (html or "").lower()
    else:
        text_length, html_length, normalized_html = _measured_lengths(text, html)
    has_frameset = "<frameset" in normalized_html or "<frame" in normalized_html
    score = 0.45
    if http_status and 200 <= http_status < 300:
        score += 0.2
    if text_length >= 20:
        score += 0.25
    elif text_length > 0:
        score += 0.15
    if html_length >= 40:
        score += 0.05
    if has_frameset and text_length < 40:
        score = min(score, 0.4)
    return min(score, 1.0)


_CONTENT_TAG_NAMES = ("iframe", "frameset", "frame", "form", "a")


def _is_tag_name_boundary(ch: str) -> bool:
    # Matches regex \b after a tag name: next char is not [A-Za-z0-9_].
    return not (ch.isalnum() or ch == "_")


def content_metrics(text: str | None, html: str | None) -> ContentMetrics:
    text_length, html_length, _ = _measured_lengths(text, html)
    counts = {"a": 0, "iframe": 0, "frame": 0, "frameset": 0, "form": 0}
    source = html or ""
    lower = source.lower()
    pos = 0
    while pos < len(lower):
        idx = lower.find("<", pos)
        if idx == -1:
            break
        start = idx + 1
        matched: str | None = None
        for name in _CONTENT_TAG_NAMES:
            end = start + len(name)
            if lower.startswith(name, start) and (end >= len(lower) or _is_tag_name_boundary(lower[end])):
                matched = name
                break
        if matched is None:
            pos = idx + 1
            continue
        counts[matched] += 1
        pos = start + len(matched)
    return {
        "visible_text_length": text_length,
        "html_length": html_length,
        "link_count": counts["a"],
        # frame_count historically combines <iframe> and <frame>.
        "frame_count": counts["iframe"] + counts["frame"],
        "form_count": counts["form"],
        "has_frameset": counts["frameset"] > 0,
        "text_to_html_ratio": round(text_length / html_length, 4) if html_length else 0.0,
    }
