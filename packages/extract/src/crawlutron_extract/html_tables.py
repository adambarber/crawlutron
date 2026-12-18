"""Table collection: header rows, colspan/rowspan degradation.

Nested tables flatten into the enclosing cell; colspan/rowspan degrade the grid.
"""

from __future__ import annotations

from crawlutron_extract.limits import CappedText, ExtractLimits


class TableBudget:
    """One expanded table-grid and table-count budget shared across srcdoc frames."""

    def __init__(self, limit: int, tables_limit: int) -> None:
        self.limit = limit
        self.tables_limit = tables_limit
        self.used = 0
        self.tables_used = 0
        self.exhausted = False
        self.capped = False

    @property
    def remaining(self) -> int:
        """Characters still available in the shared table grid budget."""
        return max(0, self.limit - self.used)

    def admit_table(self) -> bool:
        """Reserve one slot under the shared ``max_tables`` ceiling."""
        if self.tables_used >= self.tables_limit:
            self.capped = True
            return False
        self.tables_used += 1
        return True

    def release_table(self) -> None:
        """Return a reserved slot whose table was never stored."""
        self.tables_used = max(0, self.tables_used - 1)


def _push_table_markdown(parts: list[str], piece: str, state: list[int], capped: list[bool]) -> None:
    """Append markdown piece within remaining budget, setting capped on overflow."""
    if not piece or capped[0]:
        return
    remaining = state[0]
    if len(piece) > remaining:
        if remaining:
            parts.append(piece[:remaining])
            state[0] = 0
        capped[0] = True
        return
    parts.append(piece)
    state[0] = remaining - len(piece)


def _emit_table(
    parts: list[str],
    table: list[list[str]],
    has_header: bool,
    state: list[int],
    capped: list[bool],
) -> None:
    """Emit one table's markdown, returning immediately once the budget caps."""

    def emit(piece: str) -> bool:
        _push_table_markdown(parts, piece, state, capped)
        return not capped[0]

    for ri, row in enumerate(table):
        if not emit("| "):
            return
        for index, cell in enumerate(row):
            if index and not emit(" | "):
                return
            if not emit(cell):
                return
        if not emit(" |"):
            return
        if ri == 0 and has_header:
            if not emit("|"):
                return
            for index in range(len(row)):
                if index and not emit("|"):
                    return
                if not emit("---"):
                    return
            if not emit("|"):
                return


class TableCollector:
    """Collects tables during one pass."""

    def __init__(self, limits: ExtractLimits, budget: TableBudget | None = None) -> None:
        self._limits = limits
        self._grid = TableBudget(limits.max_table_chars, limits.max_tables) if budget is None else budget
        self._reserved_table = False
        self._tables: list[list[list[str]]] = []
        self._table_headers: list[bool] = []
        self._current_table: list[list[str]] | None = None
        self._current_row: list[str] | None = None
        self._current_cell: CappedText | None = None
        self._current_cell_kind: str | None = None
        self._current_row_header = False
        self._table_first_row_header = False
        self._colspan = 1
        self._rowspan = 1
        self._in_table = 0
        self._nested_table_flattened = False
        self._truncated = False
        self._table_grid_degraded = False
        self._table_cell_capped = False
        self._table_cols_capped = False
        self._rows_capped = False
        self._markdown_capped = False
        self._rowspan_pending: dict[tuple[int, int], tuple[int, str, int, int]] = {}
        self._occupied: dict[int, set[int]] = {}
        self._row_seq = 0
        self._current_row_idx = 0

    @property
    def in_table(self) -> int:
        return self._in_table

    def handle_starttag(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "table":
            self._start_table()
        elif tag == "tr":
            if self._in_table == 1:
                self._prune_stale()
                self._current_row = []
                self._current_row_idx = self._row_seq
                self._row_seq += 1
        elif tag in ("td", "th"):
            if self._in_table == 1:
                if self._rows_room():
                    self._current_cell = CappedText(self._limits.max_table_cell_chars)
                    self._current_cell_kind = tag
                else:
                    self._current_cell = None
                    self._current_cell_kind = None
            try:
                declared_colspan = int(attrs.get("colspan", "1") or "1")
            except ValueError:
                declared_colspan = 1
            if declared_colspan > self._limits.max_table_cols:
                self._table_cols_capped = True
                self._truncated = True
                self._table_grid_degraded = True
            self._colspan = min(max(1, declared_colspan), self._limits.max_table_cols)
            try:
                declared_rowspan = int(attrs.get("rowspan", "1") or "1")
            except ValueError:
                declared_rowspan = 1
            self._rowspan = min(max(1, declared_rowspan), self._limits.max_table_rows)
            if self._colspan > 1 or self._rowspan > 1:
                self._table_grid_degraded = True

    def handle_data(self, data: str) -> None:
        if self._in_table < 1 or self._current_cell is None:
            return
        self._current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            self._close_table()
        elif tag == "tr":
            self._close_row()
        elif tag in ("td", "th"):
            self._close_cell()

    def _rows_room(self) -> bool:
        return self._current_table is not None and len(self._current_table) < self._limits.max_table_rows

    def _start_table(self) -> None:
        if self._in_table > 0:
            self._nested_table_flattened = True
            self._in_table += 1
            return
        if not self._grid.admit_table():
            self._truncated = True
            return
        self._reserved_table = True
        self._in_table = 1
        self._current_table = []
        self._table_first_row_header = False
        self._occupied = {}
        self._rowspan_pending = {}
        self._row_seq = 0
        self._current_row_idx = 0

    def _close_table(self) -> None:
        if self._in_table <= 0 or self._current_table is None:
            return
        self._in_table -= 1
        if self._in_table == 0:
            self._pad_and_store_table()
            self._current_table = None

    def _release_reserved(self) -> None:
        if self._reserved_table:
            self._grid.release_table()
            self._reserved_table = False

    def _pad_and_store_table(self) -> None:
        """Pad ragged rows to the table width, charging every added slot."""
        if not self._current_table:
            self._release_reserved()
            return
        width = max(len(row) for row in self._current_table)
        missing = sum(width - len(row) for row in self._current_table)
        if missing:
            if self._grid.exhausted or missing > self._grid.remaining:
                self._truncated = True
                self._grid.capped = True
                self._grid.exhausted = True
                self._release_reserved()
                return
            self._grid.used += missing
            for row in self._current_table:
                if len(row) < width:
                    row.extend([""] * (width - len(row)))
        self._tables.append(self._current_table)
        self._table_headers.append(self._table_first_row_header)
        self._reserved_table = False

    def _prune_stale(self) -> None:
        """Drop bookings and rowspan carries whose rows are already settled."""
        self._occupied = {row: cols for row, cols in self._occupied.items() if row >= self._row_seq}
        self._rowspan_pending = {
            key: value
            for key, value in self._rowspan_pending.items()
            if value[0] > 0 and self._row_seq < value[3]
        }

    def _close_row(self) -> None:
        if self._in_table != 1 or self._current_table is None or self._current_row is None:
            return
        if len(self._current_table) >= self._limits.max_table_rows:
            self._truncated = True
            self._rows_capped = True
            self._current_row = None
            self._current_row_header = False
            return
        self._apply_rowspan_spans(self._current_row)
        if self._current_row:
            self._current_table.append(self._current_row)
            if self._current_row_header and len(self._current_table) == 1:
                self._table_first_row_header = True
        self._current_row = None
        self._current_row_header = False

    def _occupies(self, row_idx: int, col: int) -> bool:
        if col in self._occupied.get(row_idx, ()):
            return True
        return any(
            start < row_idx < end and start_col <= col < start_col + span_cols
            for (start, start_col), (remaining, _text, span_cols, end) in self._rowspan_pending.items()
            if remaining > 0
        )

    def _free_column(self, row_idx: int) -> int:
        col = 0
        while col < self._limits.max_table_cols and self._occupies(row_idx, col):
            col += 1
        return col

    def _resolve_span(self, col: int, colspan: int, rowspan: int) -> tuple[int, int]:
        available = self._limits.max_table_cols - col
        if colspan > available:
            colspan = available
            self._table_cols_capped = True
            self._table_grid_degraded = True
            self._truncated = True
        remaining_rows = self._limits.max_table_rows - len(self._current_table or ())
        if rowspan > remaining_rows:
            rowspan = max(1, remaining_rows)
            self._table_grid_degraded = True
            self._truncated = True
        return colspan, rowspan

    def _budget_cell(self, cell_text: str, colspan: int) -> str | None:
        """Charge every expanded grid slot (at least one char each) for one placed cell."""
        remaining = self._grid.remaining
        cost = max(1, len(cell_text)) * colspan
        if cost <= remaining:
            self._grid.used += cost
            return cell_text
        self._truncated = True
        self._grid.capped = True
        self._grid.exhausted = True
        per_slot = remaining // colspan
        if per_slot <= 0:
            return None
        placed = cell_text[:per_slot]
        self._grid.used += max(1, len(placed)) * colspan
        return placed

    def _write_cell(
        self,
        row: list[str],
        cell_text: str,
        kind: str | None,
        col: int,
        colspan: int,
        rowspan: int,
    ) -> None:
        row_idx = self._current_row_idx
        while len(row) < col + colspan:
            row.append("")
        for col_offset in range(colspan):
            row[col + col_offset] = cell_text
        self._occupied.setdefault(row_idx, set()).update(range(col, col + colspan))
        if kind == "th":
            self._current_row_header = True
        if rowspan > 1:
            self._table_grid_degraded = True
            self._rowspan_pending[(row_idx, col)] = (rowspan - 1, cell_text, colspan, row_idx + rowspan)

    def _close_cell(self) -> None:
        if self._in_table != 1 or self._current_row is None or self._current_cell is None:
            return
        cell = self._current_cell
        kind = self._current_cell_kind
        self._current_cell = None
        self._current_cell_kind = None
        colspan = max(1, self._colspan)
        rowspan = max(1, self._rowspan)
        self._colspan = 1
        self._rowspan = 1
        if cell.capped:
            self._table_cell_capped = True
            self._truncated = True
        if self._grid.exhausted:
            return
        cell_text = cell.result()
        row = self._current_row
        col = self._free_column(self._current_row_idx)
        if col >= self._limits.max_table_cols:
            self._table_cols_capped = True
            self._truncated = True
            return
        colspan, rowspan = self._resolve_span(col, colspan, rowspan)
        capped_text = self._budget_cell(cell_text, colspan)
        if capped_text is None:
            return
        self._write_cell(row, capped_text, kind, col, colspan, rowspan)

    def _apply_rowspan_spans(self, row: list[str]) -> None:
        """Fill pending rowspan cells into the row about to be closed.

        Carries text across the full spanned width, charging every carried slot.
        """
        if self._grid.exhausted:
            return
        row_idx = self._current_row_idx
        pending: dict[tuple[int, int], tuple[int, str, int, int]] = {}
        for (r, c), (remaining, text, span_cols, end_row) in self._rowspan_pending.items():
            if r < row_idx and remaining > 0:
                width = min(span_cols, self._limits.max_table_cols - c)
                cost = max(1, len(text)) * width
                if cost > self._grid.remaining:
                    self._truncated = True
                    self._grid.capped = True
                    self._grid.exhausted = True
                    self._rowspan_pending = {}
                    return
                self._grid.used += cost
                while len(row) < c + width:
                    row.append("")
                for col_offset in range(width):
                    row[c + col_offset] = text
                if remaining - 1 > 0:
                    pending[(r, c)] = (remaining - 1, text, span_cols, end_row)
            elif remaining > 0:
                pending[(r, c)] = (remaining, text, span_cols, end_row)
        self._rowspan_pending = pending

    def result(self) -> tuple[list[list[list[str]]], list[bool], int, bool]:
        flags: int = 0
        if self._nested_table_flattened:
            flags |= 1
        if self._table_grid_degraded:
            flags |= 2
        if self._table_cell_capped:
            flags |= 4
        if self._grid.capped:
            flags |= 8
        if self._rows_capped:
            flags |= 16
        if self._table_cols_capped:
            flags |= 32
        return self._tables, self._table_headers, flags, self._truncated or self._grid.capped

    @property
    def markdown_capped(self) -> bool:
        """True when table markdown hit its cap."""
        return self._markdown_capped

    def markdown(self, budget: int | None = None) -> str:
        """Render collected tables as markdown within ``budget`` characters."""
        limit = self._limits.max_markdown_chars if budget is None else max(0, budget)
        parts: list[str] = []
        state = [limit]
        capped = [False]
        for index, table in enumerate(self._tables):
            _emit_table(parts, table, self._table_headers[index], state, capped)
            if capped[0]:
                break
        self._markdown_capped = capped[0]
        return "".join(parts)
