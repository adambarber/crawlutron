"""PDF tier-1 text sweep: zlib-inflate streams, Tj/TJ/'/" operators.

Never returns garbled text as good; below the floor returns empty + low.
"""

from __future__ import annotations

import io
import time
from itertools import islice

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LAParams, LTChar
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfpage import PDFPage

from crawlutron_extract.deadline import PDF_DEADLINE_FLAG, deadline_spent, note_deadline
from crawlutron_extract.limits import RICH_TEXT_FLOOR, apply_caps, base_result
from crawlutron_extract.pdf_inflate import PdfInflatedRefused, inflate_bounded
from crawlutron_extract.pdf_interpreter import DeadlineInterpreter, DeadlineStop
from crawlutron_extract.pdf_tables import reconstruct_tables, tables_to_markdown

__all__ = ["extract_pdf"]

#: ASCII whitespace bytes for PDF operator scanning (matches bytes-regex \s).
_WS_BYTES = frozenset(b" \t\n\r\f\v")


def _skip_ws_bytes(data: bytes, i: int) -> int:
    n = len(data)
    while i < n and data[i] in _WS_BYTES:
        i += 1
    return i


def _iter_stream_bodies(content: bytes):
    """Yield raw stream bodies from `stream<eol>...endstream` pairs."""
    start = 0
    needle = b"stream"
    end_needle = b"endstream"
    n = len(content)
    while start < n:
        j = content.find(needle, start)
        if j < 0:
            return
        k = j + len(needle)
        if content.startswith(b"\r\n", k):
            body_start = k + 2
        elif content.startswith(b"\n", k):
            body_start = k + 1
        else:
            start = j + 1
            continue
        end = content.find(end_needle, body_start)
        if end < 0:
            # Unclosed stream: advance past this marker so later valid streams can be found.
            start = j + 1
            continue
        # If another stream start appears before endstream, this stream is unclosed/malformed;
        # skip this marker so the later valid stream can be recovered.
        probe = body_start
        swallowed = False
        while probe < end:
            nested = content.find(needle, probe, end)
            if nested == -1:
                break
            nk = nested + len(needle)
            if content.startswith(b"\r\n", nk) or content.startswith(b"\n", nk):
                swallowed = True
                break
            probe = nested + 1
        if swallowed:
            start = j + 1
            continue
        yield content[body_start:end]
        start = end + len(end_needle)


def _scan_bracket_operand(data: bytes, i: int) -> int | None:
    n = len(data)
    j = i + 1
    while j < n:
        c = data[j]
        if c == 0x5C and j + 1 < n:  # backslash escape
            j += 2
            continue
        if c == 0x5B or c == 0x5D:  # [ or ]
            break
        j += 1
    if j < n and data[j] == 0x5D:
        return j + 1
    return None


def _scan_paren_operand(data: bytes, i: int) -> int | None:
    n = len(data)
    j = i + 1
    while j < n:
        c = data[j]
        if c == 0x5C and j + 1 < n:
            j += 2
            continue
        if c == 0x28 or c == 0x29:  # ( or )
            break
        j += 1
    if j < n and data[j] == 0x29:
        return j + 1
    return None


def _scan_hex_operand(data: bytes, i: int, *, max_hex: int | None = 2000) -> int | None:
    n = len(data)
    j = i + 1
    count = 0
    while j < n:
        if max_hex is not None and count >= max_hex:
            break
        c = data[j]
        if (0x30 <= c <= 0x39) or (0x41 <= c <= 0x46) or (0x61 <= c <= 0x66):
            j += 1
            count += 1
            continue
        break
    if j < n and data[j] == 0x3E:
        return j + 1
    return None


def _match_text_op(data: bytes, i: int) -> bytes | None:
    if data.startswith(b"Tj", i):
        return b"Tj"
    if data.startswith(b"TJ", i):
        return b"TJ"
    if i < len(data) and data[i] in (0x27, 0x22):  # ' or "
        return data[i : i + 1]
    return None


def _iter_text_ops(data: bytes):
    """Yield (operand, op) for PDF text-showing operators (Tj/TJ/'/\")."""
    n = len(data)
    i = 0
    while i < n:
        c = data[i]
        if c == 0x5B:
            end = _scan_bracket_operand(data, i)
        elif c == 0x28:
            end = _scan_paren_operand(data, i)
        elif c == 0x3C:
            end = _scan_hex_operand(data, i)
        else:
            i += 1
            continue
        if end is None:
            i += 1
            continue
        j = _skip_ws_bytes(data, end)
        op = _match_text_op(data, j)
        if op is None:
            i += 1
            continue
        yield data[i:end], op
        i = j + len(op)


def _scan_number_token(data: bytes, i: int) -> int | None:
    n = len(data)
    j = i
    if j < n and data[j] in (0x2B, 0x2D):  # + -
        j += 1
    digits_start = j
    while j < n and 0x30 <= data[j] <= 0x39:
        j += 1
    if j < n and data[j] == 0x2E:  # .
        k = j + 1
        digits_after = 0
        while k < n and 0x30 <= data[k] <= 0x39:
            k += 1
            digits_after += 1
        if digits_after > 0:
            return k
        # trailing dot: fall back to integer form (regex backtracks)
    if j > digits_start:
        return j
    return None


def _iter_array_tokens(body: bytes) -> list[bytes]:
    """Tokens in a TJ array: paren strings, hex strings, and numbers."""
    out: list[bytes] = []
    n = len(body)
    i = 0
    while i < n:
        c = body[i]
        if c == 0x28:  # (
            end = _scan_paren_operand(body, i)
            if end is not None:
                out.append(body[i:end])
                i = end
                continue
        elif c == 0x3C:  # <
            end = _scan_hex_operand(body, i, max_hex=None)
            if end is not None:
                out.append(body[i:end])
                i = end
                continue
        num_end = _scan_number_token(body, i)
        if num_end is not None:
            out.append(body[i:num_end])
            i = num_end
            continue
        i += 1
    return out


#: Minimum chars on a page for its text to count as good.
_MIN_CHARS_PER_PAGE = 3

#: Minimum printable ratio for a page's text to count as good.
_MIN_PRINTABLE_RATIO = 0.6

#: Quality flag emitted when the result is below the quality floor.
_PARTIAL_FLAG = "pdf_encoding_partial"

#: Flag emitted when tier 2 produced the emitted text.
_TIER2_FLAG = "pdf_tier2"

#: Flag emitted when table reconstruction could not form a rectangular grid.
_TABLE_DEGRADED_FLAG = "pdf_table_degraded"

#: Flag emitted when a document holds more pages than max_pdf_pages can carry.
_PAGE_CAP_FLAG = "pdf_pages_capped"

#: Flag emitted when one page's tier-2 character walk hits max_pdf_page_chars.
_PAGE_CHARS_CAP_FLAG = "pdf_page_chars_capped"

#: Monotonic clock seam: tests pin it, production reads the real clock.
_now = time.monotonic


def _deadline_spent(limits) -> bool:
    """True once the document's deadline has passed; no deadline never spends."""
    return deadline_spent(limits, _now)


def _note_deadline(flags: list[str]) -> None:
    """Record the PDF deadline stop once, whichever tier or loop observed it."""
    note_deadline(flags, PDF_DEADLINE_FLAG)


def _sweep_streams(content: bytes, limits, flags: list[str]) -> tuple[list[str], bool]:
    """Sweep PDF streams for text; returns (pages, truncated).

    The deadline is checked before the stream list is read and between streams,
    so a hostile document cannot spend its whole budget inside one sweep.
    """
    if _deadline_spent(limits):
        _note_deadline(flags)
        return [], True
    pages: list[str] = []
    budget: dict[str, int] = {"used": 0}
    # Read one past the cap: it distinguishes "exactly at the ceiling" from "over it".
    streams = list(islice(_iter_stream_bodies(content), limits.max_pdf_pages + 1))
    truncated = len(streams) > limits.max_pdf_pages
    if truncated:
        flags.append(_PAGE_CAP_FLAG)
    for body in streams[: limits.max_pdf_pages]:
        if _deadline_spent(limits):
            _note_deadline(flags)
            return pages, True
        decompressed = inflate_bounded(body, limits, budget)
        if decompressed is None:
            continue
        text, spent = _text_from_stream(decompressed, limits)
        pages.append(text)
        if spent:
            _note_deadline(flags)
            return pages, True
    return pages, truncated


def _tier1_extract(content: bytes, limits, flags: list[str]) -> tuple[list[str], bool]:
    """Tier-1 PDF text sweep; returns (pages, truncated). May raise PdfInflatedRefused."""
    return _sweep_streams(content, limits, flags)


def _try_tier2(
    content: bytes, limits, text: str, quality: str, flags: list[str], truncated: bool
) -> tuple[str, str, list[str], bool, bool]:
    """Try pdfminer.six tier-2 when tier 1 is below the floor.

    Returns (text, quality, flags, truncated, tier2_used).
    """
    tier_text, tier_quality, tier_flags, tier_tables, tier_degraded, tier_truncated = _tier2_extract(
        content, limits
    )
    tier2_used = False
    if tier_quality in ("high", "medium") or tier_text:
        text = tier_text
        quality = tier_quality
        truncated, flags = tier_truncated, tier_flags
        if tier_degraded:
            flags.append(_TABLE_DEGRADED_FLAG)
        if tier_tables:
            text = text.rstrip("\n") + "\n\n" + tables_to_markdown(tier_tables)
        tier2_used = True
    elif tier_truncated:
        truncated = True
        # The rescue kept no text, but its caps still cut work short: disclose each.
        for flag in (_PAGE_CAP_FLAG, PDF_DEADLINE_FLAG):
            if flag in tier_flags and flag not in flags:
                flags.append(flag)
    return text, quality, flags, truncated, tier2_used


def extract_pdf(content: bytes, limits) -> dict:
    """Extract text from a PDF: tier-1 sweep, then pdfminer.six tier 2 below floor.

    Never raises; a tier-2 failure keeps the tier-1 result and sets a flag.
    A stream that breaches the cumulative inflated cap refuses the whole PDF.
    """
    flags: list[str] = []
    try:
        text, quality, flags, truncated = _pdf_tier1(content, limits)
    except PdfInflatedRefused as refusal:
        return base_result() | {
            "text": "",
            "markdown": "",
            "metadata": {},
            "quality_flags": [str(refusal)],
            "_quality": "failed",
        }

    # Tier 2: pdfminer.six when tier 1 is below the floor (empty or partial).
    tier2_used = False
    if quality == "low" and not text:
        if _deadline_spent(limits):
            _note_deadline(flags)
            truncated = True
        else:
            text, quality, flags, truncated, tier2_used = _try_tier2(
                content, limits, text, quality, flags, truncated
            )

    if tier2_used:
        flags.append(_TIER2_FLAG)

    return base_result() | {
        "text": text,
        "markdown": text,
        "metadata": {},
        "quality_flags": flags,
        "_quality": quality,
        "truncated": truncated,
    }


def _pdf_tier1(content: bytes, limits) -> tuple[str, str, list[str], bool]:
    """Tier-1 PDF sweep: returns (text, quality, flags, truncated)."""
    flags: list[str] = []
    pages, truncated = _sweep_streams(content, limits, flags)
    text, quality, capped = _assemble(pages, limits, flags, truncated=truncated)
    return text, quality, flags, truncated or capped


def _strip_controls(text: str) -> str:
    """Drop control characters (keep newlines) so garbled text never emits."""
    return "".join(ch for ch in text if ch.isprintable() or ch == "\n")


def _assemble(
    pages: list[str], limits, flags: list[str], *, truncated: bool = False
) -> tuple[str, str, bool]:
    """Join good pages; below the floor returns empty + partial flag.

    A capped parse never reaches ``high``: truncation is a quality signal, flagged
    by ``apply_caps`` so a trimmed document is disclosed, never silently shortened.
    """
    good: list[str] = []
    for page in pages:
        chars = len(page)
        if chars == 0:
            continue
        printable = sum(1 for ch in page if ch.isprintable() or ch == "\n")
        if chars >= _MIN_CHARS_PER_PAGE and printable / chars >= _MIN_PRINTABLE_RATIO:
            good.append(page)
    if not good:
        flags.append(_PARTIAL_FLAG)
        return "", "low", False
    text = _strip_controls("\n".join(good))
    text, capped = apply_caps(text, limits, flags)
    truncated = truncated or capped
    quality = "high" if len(text) >= RICH_TEXT_FLOOR and not truncated else "medium"
    return text, quality, capped


def _extract_strings(operand: bytes) -> list[str]:
    """Pull the showable strings out of a text-showing operator's operand."""
    if operand.startswith(b"["):
        return _array_strings(operand[1:-1])
    if operand.startswith(b"<"):
        return [_hex_to_text(operand[1:-1])]
    return [_unescape_pdf_string(operand[1:-1])]


def _array_strings(body: bytes) -> list[str]:
    """Strings from a TJ array; numeric elements and adjacent strings add kerning spacing."""
    out: list[str] = []
    prev_was_string = False
    for token in _iter_array_tokens(body):
        if token.startswith(b"(") or token.startswith(b"<"):
            if prev_was_string:
                out.append(" ")
            if token.startswith(b"("):
                out.append(_unescape_pdf_string(token[1:-1]))
            else:
                out.append(_hex_to_text(token[1:-1]))
            prev_was_string = True
        else:
            out.append(" ")
            prev_was_string = False
    return out


def _unescape_pdf_string(raw: bytes) -> str:
    """Unescape a PDF literal string to text."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b == 0x5C and i + 1 < n:  # backslash escape
            nxt = raw[i + 1]
            mapping = {0x6E: "\n", 0x52: "\r", 0x74: "\t", 0x62: "\b", 0x66: "\f"}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if nxt in (0x28, 0x29, 0x5C):  # ( ) \
                out.append(chr(nxt))
                i += 2
                continue
            if 0x30 <= nxt <= 0x37:  # octal \ooo
                digits = []
                j = i + 1
                while j < n and j - (i + 1) < 3 and 0x30 <= raw[j] <= 0x37:
                    digits.append(raw[j])
                    j += 1
                if digits:
                    out.append(chr(int(bytes(digits), 8)))
                    i = j
                    continue
            out.append(chr(nxt))
            i += 2
            continue
        out.append(chr(b))
        i += 1
    return "".join(out)


def _hex_to_text(raw: bytes) -> str:
    """Decode a hex string to text (lossy on odd/truncated input)."""
    try:
        return bytes.fromhex(raw.decode("ascii", errors="replace")).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _text_from_stream(decompressed: str, limits) -> tuple[str, bool]:
    """Gather the strings operated on by Tj/TJ/'/" in one stream, with spacing.

    Returns (text, spent): past the deadline the text gathered so far is kept and
    the sweep stops, so one stream cannot spend the whole document budget.
    """
    parts: list[str] = []
    for operand, op in _iter_text_ops(decompressed.encode("utf-8", errors="replace")):
        if _deadline_spent(limits):
            return "".join(parts), True
        strings = _extract_strings(operand)
        if op in (b"'", b'"'):
            parts.append("\n")
        parts.extend(strings)
        if op == b"TJ":
            parts.append(" ")
    return "".join(parts), False


def _page_layouts(content: bytes, limits):
    """Yield pdfminer page layouts one at a time, deadline-checked per page and operator."""
    if _deadline_spent(limits):
        raise DeadlineStop
    resource_manager = PDFResourceManager(caching=False)
    device = PDFPageAggregator(resource_manager, laparams=LAParams())
    interpreter = DeadlineInterpreter(resource_manager, device, lambda: _deadline_spent(limits))
    document = PDFPage.get_pages(io.BytesIO(content), caching=False)
    while True:
        if _deadline_spent(limits):
            raise DeadlineStop
        try:
            page = next(document)
        except StopIteration:
            return
        if _deadline_spent(limits):
            raise DeadlineStop
        interpreter.process_page(page)
        layout = device.get_result()
        device.result = None
        yield layout


def _tier2_extract(content: bytes, limits) -> tuple[str, str, list[str], list, bool, bool]:
    """pdfminer.six tier 2: layout-aware text + table reconstruction. Never raises.

    Deadline stops before document open, each page pull and each operator inside a page.
    """
    deadline_hit = False
    pages_truncated = False
    partial_error = False
    page_texts: list[str] = []
    tables: list = []
    degraded = False
    chars_capped = False
    processed = 0
    try:
        page_walk = iter(_page_layouts(content, limits))
        while True:
            if _deadline_spent(limits):
                raise DeadlineStop
            try:
                page = next(page_walk)
            except StopIteration:
                break
            if _deadline_spent(limits):
                raise DeadlineStop
            if processed >= limits.max_pdf_pages:
                pages_truncated = True
                page = None
                break
            text, page_tables, page_degraded, page_capped = _tier2_page(page, limits.max_pdf_page_chars)
            page = None
            page_texts.append(text)
            tables.extend(page_tables)
            degraded = degraded or page_degraded
            chars_capped = chars_capped or page_capped
            processed += 1
    except DeadlineStop:
        deadline_hit = True
    except Exception:
        if not page_texts and not tables:
            return "", "low", [], [], False, False
        partial_error = True
    truncated = pages_truncated or chars_capped or deadline_hit or partial_error
    assembled: list[str] = []
    text, quality, capped = _assemble(page_texts, limits, assembled, truncated=truncated)
    truncated = truncated or capped
    if partial_error and _PARTIAL_FLAG not in assembled:
        assembled.append(_PARTIAL_FLAG)
    if not text:
        quality = "low"
    flags = assembled + [
        flag
        for flag, fired in (
            (_PAGE_CAP_FLAG, pages_truncated),
            (_PAGE_CHARS_CAP_FLAG, chars_capped),
            (PDF_DEADLINE_FLAG, deadline_hit),
        )
        if fired
    ]
    return text, quality, flags, tables, degraded, truncated


def _tier2_page(page, cap: int) -> tuple[str, list, bool, bool]:
    """One page's text, rectangular tables, degrade flag, and char-cap flag."""
    chars: list[tuple[float, float, str]] = []
    _collect_chars(page, chars, cap)
    capped = len(chars) > cap
    del chars[cap:]
    text = _chars_to_text(chars)
    grids, degraded = reconstruct_tables(chars)
    return text, grids, degraded, capped


def _collect_chars(obj, out: list, cap: int) -> None:
    """Collect (x0, y0, text) per LTChar, stopping one char past ``cap``.

    Reading the one extra char is what tells "exactly at the ceiling" from "over
    it", the same exactness the page cap keeps on the page dimension.
    """
    if len(out) > cap:
        return
    if isinstance(obj, LTChar):
        out.append((round(obj.x0, 1), round(obj.y0, 1), obj.get_text()))
    elif hasattr(obj, "_objs"):
        for child in obj._objs:
            _collect_chars(child, out, cap)
            if len(out) > cap:
                return


def _chars_to_text(chars: list) -> str:
    """Render collected chars as reading-order text, stripping non-printable."""
    lines: dict[float, list] = {}
    for x, y, ch in chars:
        lines.setdefault(y, []).append((x, ch))
    out: list[str] = []
    for y in sorted(lines, reverse=True):
        row = "".join(ch for _, ch in sorted(lines[y]))
        if any(c.isprintable() or c == "\n" for c in row):
            out.append(row)
    return "\n".join(out)
