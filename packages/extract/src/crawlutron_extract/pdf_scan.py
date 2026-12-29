"""PDF stream/token scanning and string decoding helpers.

Linear scans over PDF content/operator bytes.
"""

from __future__ import annotations

__all__ = [
    "_array_strings",
    "_extract_strings",
    "_hex_to_text",
    "_iter_array_tokens",
    "_iter_stream_bodies",
    "_iter_text_ops",
    "_scan_bracket_operand",
    "_scan_hex_operand",
    "_scan_number_token",
    "_scan_paren_operand",
    "_skip_ws_bytes",
    "_unescape_pdf_string",
]

#: ASCII whitespace bytes for PDF operator scanning (matches bytes-regex \s).
_WS_BYTES = frozenset(b" \t\n\r\f\v")


def _skip_ws_bytes(data: bytes, i: int) -> int:
    n = len(data)
    while i < n and data[i] in _WS_BYTES:
        i += 1
    return i


def _iter_stream_bodies(content: bytes):
    """Yield raw stream bodies from `stream<eol>...endstream` pairs.

    Parity with old lazy finditer: next endstream after a real marker; no nested heuristic."""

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
        yield content[body_start:end]
        start = end + len(end_needle)


def _scan_delimited_operand(data: bytes, i: int, close: int, *stops: int) -> int | None:
    n = len(data)
    j = i + 1
    while j < n:
        c = data[j]
        if c == 0x5C and j + 1 < n:
            j += 2
            continue
        if c in stops:
            break
        j += 1
    if j < n and data[j] == close:
        return j + 1
    return None


def _scan_bracket_operand(data: bytes, i: int) -> int | None:
    return _scan_delimited_operand(data, i, 0x5D, 0x5B, 0x5D)


def _scan_paren_operand(data: bytes, i: int) -> int | None:
    return _scan_delimited_operand(data, i, 0x29, 0x28, 0x29)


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
