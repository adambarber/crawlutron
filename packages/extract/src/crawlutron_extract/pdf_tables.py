"""PDF table reconstruction: rows from char geometry, cells from x gaps, GFM output.

Pure geometry over (x, y, ch) triples: no PDF parsing, so the tier-2 page walk
in pdf_pass hands it chars and keeps only the layout concerns.
"""

from __future__ import annotations

import math

#: Vertical proximity tolerance (in points) for grouping chars into one row.
_ROW_Y_TOLERANCE = 3.0

#: Horizontal gap (in points) that starts a new cell within a row.
#: Must exceed intra-word char spacing (~8-10pt) but stay below column gaps.
_CELL_X_GAP = 20.0

#: A row needs at least this many cells to be treated as a table row.
_MIN_TABLE_CELLS = 2

#: Vertical bin (in points) the row index keys on: one tolerance window plus the tolerance.
_ROW_BIN = _ROW_Y_TOLERANCE * 2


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


def reconstruct_tables(chars: list) -> tuple[list, bool]:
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


def tables_to_markdown(tables: list) -> str:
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
