"""PDF tier-1 text sweep: zlib-inflate streams, Tj/TJ/'/" operators.

Never returns garbled text as good; below the floor returns empty + low.
"""

from __future__ import annotations

import io
import math
import zlib
from collections.abc import Iterable
from itertools import islice

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTChar

from crawlutron_extract.limits import RICH_TEXT_FLOOR, apply_caps, base_result
from safe_url.safe_regex import compile_bounded, match_bounded

__all__ = ["extract_pdf"]

#: Text-showing operators and their preceding operand (array, paren string or hex).
_TEXT_OP_RE = compile_bounded(
    rb"(\[(?:[^\[\]]|\\.)*\]|\((?:[^()\\]|\\.)*\)|<[0-9A-Fa-f]{0,2000}>)\s*(Tj|TJ|'|\")"
)

#: stream/endstream pair; capture the (possibly compressed) stream body.
_STREAM_RE = compile_bounded(rb"(?s)stream\r?\n(.*?)endstream")

#: TJ array string/hex/number tokens.
_ARRAY_STRING_RE = compile_bounded(rb"\((?:[^()\\]|\\.)*\)|<[0-9A-Fa-f]*>|[-+]?[0-9]*\.?[0-9]+")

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


#: Raised internally when a PDF stream breaches the cumulative inflated cap;
#: extract_pdf converts it to a refused result with a named flag.
class _PdfInflatedRefused(Exception):
    """Internal signal: a PDF stream exceeded its inflated-byte cap."""


#: Vertical proximity tolerance (in points) for grouping chars into one row.
_ROW_Y_TOLERANCE = 3.0

#: Horizontal gap (in points) that starts a new cell within a row.
#: Must exceed intra-word char spacing (~8-10pt) but stay below column gaps.
_CELL_X_GAP = 20.0

#: A row needs at least this many cells to be treated as a table row.
_MIN_TABLE_CELLS = 2

#: Vertical bin (in points) the row index keys on: one tolerance window plus the tolerance.
_ROW_BIN = _ROW_Y_TOLERANCE * 2


def _sweep_streams(content: bytes, limits, flags: list[str]) -> tuple[list[str], bool]:
    """Sweep PDF streams for text; returns (pages, truncated)."""
    pages: list[str] = []
    budget: dict[str, int] = {"used": 0}
    truncated = False
    streams, truncated = _take_pages(match_bounded(_STREAM_RE, content, op="finditer"), limits.max_pdf_pages)
    if truncated:
        flags.append(_PAGE_CAP_FLAG)
    for m in streams:
        body = m.group(1)
        decompressed = _inflate(body, limits, budget)
        if decompressed is None:
            continue
        pages.append(_text_from_stream(decompressed))
    return pages, truncated


def _tier1_extract(content: bytes, limits, flags: list[str]) -> tuple[list[str], bool]:
    """Tier-1 PDF text sweep; returns (pages, truncated). May raise _PdfInflatedRefused."""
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
            text = text.rstrip("\n") + "\n\n" + _tables_to_markdown(tier_tables)
        tier2_used = True
    elif tier_truncated:
        truncated = True
        if _PAGE_CAP_FLAG not in flags:
            flags.append(_PAGE_CAP_FLAG)
    return text, quality, flags, truncated, tier2_used


def extract_pdf(content: bytes, limits) -> dict:
    """Extract text from a PDF: tier-1 sweep, then pdfminer.six tier 2 below floor.

    Never raises; a tier-2 failure keeps the tier-1 result and sets a flag.
    A stream that breaches the cumulative inflated cap refuses the whole PDF.
    """
    flags: list[str] = []
    try:
        text, quality, flags, truncated = _pdf_tier1(content, limits)
    except _PdfInflatedRefused as refusal:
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
    text, quality = _assemble(pages, limits, flags, truncated=truncated)
    return text, quality, flags, truncated


def _inflate(body: bytes, limits, budget: dict[str, int]) -> str | None:
    """zlib-decompress a stream body, bounded by max_length and the cumulative cap.

    Falls back to raw text for non-zlib bodies. Raises _PdfInflatedRefused when
    decompressed output would exceed the remaining cumulative budget.
    """
    try:
        decompressor = zlib.decompressobj()
        remaining = limits.max_pdf_inflated_bytes - budget["used"]
        decompressed = decompressor.decompress(body, remaining + 1)
        if len(decompressed) > remaining:
            raise _PdfInflatedRefused("pdf_inflated_exceeds_cumulative_cap")
        decompressed += decompressor.flush()
        if len(decompressed) > remaining:
            raise _PdfInflatedRefused("pdf_inflated_exceeds_cumulative_cap")
        budget["used"] += len(decompressed)
        return decompressed.decode("utf-8", errors="replace")
    except _PdfInflatedRefused:
        raise
    except Exception:
        return body.decode("utf-8", errors="replace")


def _strip_controls(text: str) -> str:
    """Drop control characters (keep newlines) so garbled text never emits."""
    return "".join(ch for ch in text if ch.isprintable() or ch == "\n")


def _take_pages[PageT](pages: Iterable[PageT], cap: int) -> tuple[list[PageT], bool]:
    """Consume at most ``cap`` pages; the flag says the source had more.

    Reading ``cap + 1`` is what distinguishes "exactly at the ceiling" from "over
    it", so the cap is exact on both sides and the layout work stays bounded.
    """
    kept = list(islice(pages, cap + 1))
    return kept[:cap], len(kept) > cap


def _assemble(pages: list[str], limits, flags: list[str], *, truncated: bool = False) -> tuple[str, str]:
    """Join good pages; below the floor returns empty + partial flag.

    A capped parse never reaches ``high``: truncation is a quality signal, not a
    silent trim of a document that looked complete.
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
        return "", "low"
    text = _strip_controls("\n".join(good))
    text, _ = apply_caps(text, limits)
    quality = "high" if len(text) >= RICH_TEXT_FLOOR and not truncated else "medium"
    return text, quality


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
    for token in match_bounded(_ARRAY_STRING_RE, body, op="findall"):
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


def _text_from_stream(decompressed: str) -> str:
    """Gather the strings operated on by Tj/TJ/'/" in one stream, with spacing."""
    parts: list[str] = []
    for m in match_bounded(_TEXT_OP_RE, decompressed.encode("utf-8", errors="replace"), op="finditer"):
        operand, op = m.group(1), m.group(2)
        strings = _extract_strings(operand)
        if op in (b"'", b'"'):
            parts.append("\n")
        parts.extend(strings)
        if op == b"TJ":
            parts.append(" ")
    return "".join(parts)


def _tier2_extract(content: bytes, limits) -> tuple[str, str, list[str], list, bool, bool]:
    """pdfminer.six tier 2: layout-aware text + table reconstruction. Never raises.

    Both dimensions are bounded: max_pdf_pages bounds how many pages are walked
    and max_pdf_page_chars bounds how far into any one page the walk goes.
    """
    try:
        pages, pages_truncated = _take_pages(
            extract_pages(io.BytesIO(content), laparams=LAParams()), limits.max_pdf_pages
        )
    except Exception:
        return "", "low", [], [], False, False
    page_texts: list[str] = []
    tables: list = []
    degraded = False
    chars_capped = False
    for page in pages:
        text, page_tables, page_degraded, page_capped = _tier2_page(page, limits.max_pdf_page_chars)
        page_texts.append(text)
        tables.extend(page_tables)
        degraded = degraded or page_degraded
        chars_capped = chars_capped or page_capped
    truncated = pages_truncated or chars_capped
    text, quality = _assemble(page_texts, limits, [], truncated=truncated)
    if not text:
        quality = "low"
    flags = [
        flag
        for flag, fired in ((_PAGE_CAP_FLAG, pages_truncated), (_PAGE_CHARS_CAP_FLAG, chars_capped))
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
    grids, degraded = _reconstruct_tables(chars)
    return text, grids, degraded, capped


def _collect_chars(obj, out: list, cap: int) -> None:
    """Collect (x0, y0, text) per LTChar, stopping one char past ``cap``.

    Reading the one extra char is what tells "exactly at the ceiling" from "over
    it", the same exactness ``_take_pages`` keeps on the page dimension.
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


def _row_bin(key: float) -> int:
    """The y-bin a row key indexes (one tolerance window plus the tolerance)."""
    return math.floor(key / _ROW_BIN)


def _row_matches(y: float, key: float) -> bool:
    """True when ``y`` falls inside ``key``'s vertical tolerance window."""
    return abs(key - y) <= _ROW_Y_TOLERANCE


def _group_chars_into_rows(chars: list) -> dict[float, list]:
    """Group (x, y, ch) into rows, first match over the rows that can match.

    Only the char's y-bin and its neighbours hold rows within tolerance, so per
    char the scan is a handful of rows, never every row: quadratic work dies here.
    """
    rows: dict[float, list] = {}
    index: dict[int, list[float]] = {}
    first_seen: dict[float, int] = {}
    for x, y, ch in chars:
        bin_of = _row_bin(y)
        candidates: list[float] = []
        for offset in (-1, 0, 1):
            for key in index.get(bin_of + offset, ()):
                if key not in candidates:
                    candidates.append(key)
        hits = [key for key in candidates if _row_matches(y, key)]
        if hits:
            rows[min(hits, key=lambda hit: first_seen[hit])].append((x, ch))
            continue
        rows[y] = [(x, ch)]
        index.setdefault(bin_of, []).append(y)
        first_seen[y] = len(first_seen)
    return rows


def _reconstruct_tables(chars: list) -> tuple[list, bool]:
    """Group chars into rows/cells by y/x proximity; return (grids, degraded).

    degraded is True only when a column-aligned table region cannot form a
    rectangular grid; ordinary prose never trips it.
    """
    rows = _group_chars_into_rows(chars)
    cell_rows: list[tuple[list[float], list[str]]] = []
    for y in sorted(rows, reverse=True):
        row_chars = sorted(rows[y], key=lambda t: t[0])
        start_xs: list[float] = []
        texts: list[str] = []
        cur_x: list[float] = []
        cur_ch: list[str] = []
        prev_x: float | None = None
        for x, ch in row_chars:
            if prev_x is not None and x - prev_x > _CELL_X_GAP:
                start_xs.append(cur_x[0])
                texts.append("".join(cur_ch))
                cur_x = []
                cur_ch = []
            cur_x.append(x)
            cur_ch.append(ch)
            prev_x = x
        if cur_x:
            start_xs.append(cur_x[0])
            texts.append("".join(cur_ch))
        if len(texts) >= _MIN_TABLE_CELLS:
            cell_rows.append((start_xs, texts))
    if len(cell_rows) < 2:
        return [], False
    # Column count = the width shared by at least two rows (a real table).
    counts: dict[int, int] = {}
    for _, texts in cell_rows:
        counts[len(texts)] = counts.get(len(texts), 0) + 1
    col_count = max(counts, key=lambda w: (counts[w], -w)) if counts else 0
    if col_count < 2:
        return [], False
    regular = [r for r in cell_rows if len(r[1]) == col_count]
    if len(regular) < 2:
        return [], False
    # Column-aligned when each column's start-x is consistent across rows.
    aligned = True
    for j in range(col_count):
        xs = [r[0][j] for r in regular]
        if max(xs) - min(xs) > 12.0:
            aligned = False
            break
    if not aligned:
        return [], True
    grid = [texts for _, texts in regular]
    return [grid], False


def _tables_to_markdown(tables: list) -> str:
    """Emit rectangular grids as GFM tables; header row + separator + data rows."""
    blocks: list[str] = []
    for grid in tables:
        if not grid:
            continue
        width = len(grid[0])
        lines = [
            "| " + " | ".join(grid[0]) + " |",
            "| " + " | ".join("---" for _ in range(width)) + " |",
        ]
        for row in grid[1:]:
            lines.append("| " + " | ".join(row) + " |")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
