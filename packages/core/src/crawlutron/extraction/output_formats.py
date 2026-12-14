"""Multiple output formats for crawl results.

Serializes the unified list-of-dicts result into wire formats (json/jsonl/ndjson/markdown/csv);
``OutputFormat`` is the only place the set is written, so annotation and dispatch cannot drift.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from typing import Literal, get_args

from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import dump_json

#: The formats a caller may name. ``Literal`` needs literal members, and this
#: module dispatches on them; everything else derives from this set.
OutputFormat = Literal["json", "jsonl", "ndjson", "markdown", "csv"]

#: Derived from the annotation above: a second hand-kept copy of one set is
#: drift nothing tests, and it is what this module used to carry.
SUPPORTED_OUTPUT_FORMATS: tuple[str, ...] = get_args(OutputFormat)


def safe_value(val: object) -> str:
    if isinstance(val, Mapping):
        return dump_json(val, ensure_ascii=False)
    if isinstance(val, list):
        return dump_json(val, ensure_ascii=False)
    return "" if val is None else str(val)


def serialize_results(results: list[dict[str, JsonValue]], fmt: str | None) -> tuple[str, str]:
    """Return ``(body, media_type)`` for ``results`` in the requested ``fmt``.

    Raises ``ValueError("unsupported_output_format")`` for unknown formats.
    """
    fmt = (fmt or "json").lower()
    if fmt == "json":
        return (
            dump_json(results, ensure_ascii=False, indent=2),
            "application/json",
        )
    if fmt in ("jsonl", "ndjson"):
        lines = [dump_json(r, ensure_ascii=False) for r in results]
        return "\n".join(lines), "application/x-ndjson"
    if fmt == "markdown":
        return _to_markdown(results), "text/markdown; charset=utf-8"
    if fmt == "csv":
        return _to_csv(results), "text/csv; charset=utf-8"
    raise ValueError(f"unsupported_output_format: {fmt}")


def _to_markdown(results: list[dict[str, JsonValue]]) -> str:
    sections: list[str] = []
    for r in results:
        url = r.get("final_url") or r.get("normalized_url") or r.get("original_url") or "unknown"
        lines = [f"# {safe_value(url)}", ""]
        lines.append(f"- status: {safe_value(r.get('status'))}")
        lines.append(f"- classification: {safe_value(r.get('classification'))}")
        lines.append(f"- selected_strategy: {safe_value(r.get('selected_strategy'))}")
        lines.append(f"- quality_score: {safe_value(r.get('quality_score'))}")
        if r.get("error"):
            lines.append(f"- error: {safe_value(r.get('error'))}")
        md = r.get("markdown")
        if md:
            lines.append("")
            lines.append("## Content")
            lines.append("")
            lines.append(safe_value(md))
        lines.append("")
        lines.append("```json")
        lines.append(dump_json(r, ensure_ascii=False, indent=2))
        lines.append("```")
        lines.append("")
        sections.append("\n".join(lines))
    return "\n".join(sections)


_CSV_COLUMNS = [
    "original_url",
    "normalized_url",
    "final_url",
    "status",
    "classification",
    "selected_strategy",
    "quality_score",
    "discovered_link_count",
    "error",
    "http_status",
]

# CSV/Excel formula injection guard (#csv-injection): spreadsheets execute cells
# starting with one of ``= + - @`` (or TAB / CR); a leading quote neutralizes them.
_CSV_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")


def csv_neutralize(value: str) -> str:
    """Escape a CSV cell a spreadsheet would execute as a formula.

    Every non-empty cell is neutralized: the column a cell lands in cannot make a
    formula trigger safe, and spreadsheets ignore whitespace before a trigger.
    """
    if not value:
        return value
    # Only spaces are stripped: a TAB or CR trigger is itself the first character.
    probe = value.lstrip(" ") or value
    if probe[0] in _CSV_FORMULA_PREFIXES:
        return "'" + value
    return value


def _to_csv(results: list[dict[str, JsonValue]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for r in results:
        row: dict[str, str] = {c: csv_neutralize(safe_value(r.get(c))) for c in _CSV_COLUMNS}
        writer.writerow(row)
    return buf.getvalue()
