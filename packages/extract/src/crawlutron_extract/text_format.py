"""Text format extraction: CSV, JSON, XML in a single pass each.

Never raises on hostile input. XML with DTD is refused (not expanded).
All outputs bounded by ExtractLimits; every list capped and carries truncated.
"""

from __future__ import annotations

import csv
import io
from typing import cast

from lxml import etree

from crawlutron_extract.json_door import (
    DEPTH_REFUSED,
    MAX_JSON_DEPTH,
    JsonRefused,
    json_depth,
    parse_json,
)
from crawlutron_extract.limits import apply_caps, empty_result

__all__ = ["DOCTYPE_RE", "extract_text_format"]

_DOCTYPE_NEEDLE = "doctype"
_JSON_DEPTH_REFUSED_FLAG = "json_depth_refused"
_JSON_PARSE_ERROR_FLAG = "json_parse_error"


class _DoctypePattern:
    """Linear DOCTYPE detector; compat shim exposing ``.search(content)``."""

    __slots__ = ()

    def search(self, content: str) -> bool:
        return _has_doctype(content)


#: DOCTYPE must be refused: never expand external entities (XML bomb).
DOCTYPE_RE = _DoctypePattern()


def _has_doctype(content: str) -> bool:
    """Return True when content contains ``<!DOCTYPE`` followed by whitespace.

    Linear scan, case-insensitive, no regex (``#2408``).
    """
    end = len(content) - 10
    i = 0
    while i <= end:
        if content[i] == "<" and content[i + 1] == "!":
            if (
                content[i + 2].lower() == "d"
                and content[i + 3].lower() == "o"
                and content[i + 4].lower() == "c"
                and content[i + 5].lower() == "t"
                and content[i + 6].lower() == "y"
                and content[i + 7].lower() == "p"
                and content[i + 8].lower() == "e"
                and content[i + 9].isspace()
            ):
                return True
        i += 1
    return False


def _strip_xml_declaration(content: str) -> str:
    r"""Strip a leading XML declaration (``<?xml ...?>``) if present.

    Matches the former ``^\s*<\?xml[^>]*\?>`` (case-insensitive) with count=1.
    Linear scan, no regex (``#2408``).
    """
    n = len(content)
    i = 0
    while i < n and content[i].isspace():
        i += 1
    if i + 5 > n:
        return content
    if content[i] != "<" or content[i + 1] != "?":
        return content
    if (
        content[i + 2].lower() != "x"
        or content[i + 3].lower() != "m"
        or content[i + 4].lower() != "l"
    ):
        return content
    j = i + 5
    while j < n and content[j] != ">":
        j += 1
    if j >= n or content[j - 1] != "?":
        return content
    return content[j + 1 :]


def extract_text_format(
    content: str,
    content_type: str,
    limits,
) -> dict[str, object]:
    """Extract from CSV/JSON/XML text formats. Never raises."""
    ctype = content_type.lower()
    if "csv" in ctype:
        return _extract_csv(content, limits)
    if "json" in ctype or "jsonl" in ctype:
        return _extract_json(content, limits)
    if "xml" in ctype:
        return _extract_xml(content, limits)
    return empty_result("unsupported_content_type")


def _extract_csv(content: str, limits) -> dict[str, object]:
    """Parse CSV with embedded newlines and mixed line endings. Bounded rows."""
    if len(content.encode("utf-8")) > limits.max_input_bytes:
        return empty_result("csv_input_capped", ["csv_input_capped"])
    flags: list[str] = []
    rows: list[list[str]] = []
    truncated = False

    # Normalize line endings: \r\n and \r -> \n for consistent parsing.
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")

    try:
        reader = csv.reader(io.StringIO(normalized))
        for row in reader:
            if len(rows) >= limits.max_table_rows:
                truncated = True
                flags.append("table_rows_capped")
                break
            rows.append(row)
    except csv.Error:
        flags.append("csv_parse_error")
        return empty_result("csv_parse_error", ["csv_parse_error"])

    if not rows:
        return empty_result("empty_csv", [])

    text = "\n".join(" | ".join(r) for r in rows)
    markdown = _csv_to_markdown(rows, limits, flags)
    metadata = {"rows": str(len(rows))}
    text, capped = apply_caps(text, limits, flags)
    truncated = truncated or capped

    quality = _csv_quality(rows, truncated, flags)
    return _text_format_result(
        text=text,
        markdown=markdown,
        metadata=metadata,
        tables=rows[: limits.max_table_rows],
        truncated=truncated,
        quality=quality,
        flags=flags,
    )


def _csv_to_markdown(rows: list[list[str]], limits, flags: list[str]) -> str:
    """Render CSV rows as markdown table, capped by max_table_rows/cols."""
    if not rows:
        return ""
    max_rows = limits.max_table_rows
    max_cols = limits.max_table_cols
    out: list[str] = []
    header = rows[0]
    out.append("| " + " | ".join(header[:max_cols]) + " |")
    out.append("| " + " | ".join("---" for _ in range(min(len(header), max_cols))) + " |")
    for row in rows[1:max_rows]:
        out.append("| " + " | ".join(row[:max_cols]) + " |")
    if len(rows) > max_rows:
        flags.append("table_rows_capped")
    return "\n".join(out)


def _csv_quality(rows: list[list[str]], truncated: bool, flags: list[str]) -> str:
    """CSV quality: MEDIUM if data present, LOW if truncated or empty.

    Text formats have no main-content element, so they cap at medium.
    """
    if not rows or all(not any(r) for r in rows):
        return "low"
    return "medium"


def _admit_json_body(content: str, limits, flags: list[str]) -> tuple[object | None, str]:
    """The whole body, else its lines: ``(value, refusal)``.

    ``refusal`` names the empty-result reason when neither shape admits; a depth
    refusal is reported as such, so no caller re-scans the text for nesting.
    """
    try:
        return parse_json(content, max_bytes=limits.max_input_bytes, max_depth=MAX_JSON_DEPTH), ""
    except JsonRefused as refusal:
        if refusal.reason == DEPTH_REFUSED:
            return None, _JSON_DEPTH_REFUSED_FLAG
    parsed: list[object] = []
    for raw in content.split("\n"):
        line = raw.strip()
        if not line:
            continue
        try:
            parsed.append(parse_json(line, max_bytes=limits.max_input_bytes))
        except JsonRefused as refusal:
            if refusal.reason == DEPTH_REFUSED:
                return None, _JSON_DEPTH_REFUSED_FLAG
            flags.append("jsonl_parse_error")
            break
    if not parsed:
        return None, _JSON_PARSE_ERROR_FLAG
    flags.append("jsonl_format")
    return parsed, ""


def _extract_json(content: str, limits) -> dict[str, object]:
    """Parse JSON/JSONL with bounded nesting depth. Never raises."""
    flags: list[str] = []

    # Refuse oversized input before any parse or JSONL re-split attempt, so a
    # body above the byte cap cannot be admitted line-by-line as JSONL.
    if len(content.encode("utf-8")) > limits.max_input_bytes:
        return empty_result("json_input_capped", ["json_input_capped"])

    data, refusal = _admit_json_body(content, limits, flags)
    if data is None:
        return empty_result(refusal, [refusal])

    depth = json_depth(data)
    truncated = False
    if depth > MAX_JSON_DEPTH:
        flags.append("json_depth_capped")
        truncated = True

    text = _json_to_text(data, limits, flags)
    metadata = {"depth": str(depth)}
    text, capped = apply_caps(text, limits, flags)
    truncated = truncated or capped

    # A text format carries no main-content element, so an admitted payload caps
    # at medium: there is no higher band and no empty-payload band below it.
    return _text_format_result(
        text=text,
        markdown=text,
        metadata=metadata,
        tables=[],
        truncated=truncated,
        quality="medium",
        flags=flags,
    )


def _json_to_text(obj: object, limits, flags: list[str]) -> str:
    """Render JSON as bounded text."""
    if isinstance(obj, (str, int, float, bool, type(None))):
        return str(obj)
    if isinstance(obj, list):
        parts = [_json_to_text(item, limits, flags) for item in obj[: limits.max_table_rows]]
        if len(obj) > limits.max_table_rows:
            flags.append("json_list_capped")
        return "\n".join(parts)
    if isinstance(obj, dict):
        parts = [
            f"{k}: {_json_to_text(v, limits, flags)}" for k, v in list(obj.items())[: limits.max_table_rows]
        ]
        if len(obj) > limits.max_table_rows:
            flags.append("json_dict_capped")
        return "\n".join(parts)
    return ""


def _extract_xml(content: str, limits) -> dict[str, object]:
    """Extract text from XML with a strict lxml parse; refuse DTD and bad markup."""
    if len(content.encode("utf-8")) > limits.max_input_bytes:
        return empty_result("xml_input_capped", ["xml_input_capped"])
    flags: list[str] = []

    truncated = False
    if _has_doctype(content):
        flags.append("xml_dtd_refused")
        return empty_result("xml_dtd_refused", ["xml_dtd_refused"])

    parser = etree.XMLParser(
        resolve_entities=False,
        recover=False,
        huge_tree=False,
        load_dtd=False,
        dtd_validation=False,
        no_network=True,
        remove_comments=True,
        remove_pis=True,
    )
    # The caller already decoded bytes; drop a stale encoding declaration so
    # lxml cannot mis-decode the re-encoded text.
    body = _strip_xml_declaration(content)
    try:
        root = etree.fromstring(body.encode("utf-8"), parser)
    except (etree.XMLSyntaxError, ValueError):
        flags.append("xml_parse_error")
        return empty_result("xml_parse_error", ["xml_parse_error"])

    root_name = etree.QName(root).localname if isinstance(root.tag, str) else ""
    text = " ".join(" ".join(root.itertext()).split())
    text, truncated = apply_caps(text, limits, flags)

    quality = "low" if truncated or flags else "medium"
    return _text_format_result(
        text=text,
        markdown=text,
        metadata={"root": root_name},
        tables=[],
        truncated=truncated,
        quality=quality,
        flags=flags,
    )


def _text_format_result(
    *,
    text: str,
    markdown: str,
    metadata: dict[str, str],
    tables: list,
    truncated: bool,
    quality: str,
    flags: list[str],
) -> dict[str, object]:
    """Build a text-format result dict with common fields."""
    return {
        "text": text,
        "markdown": markdown,
        "metadata": metadata,
        "links": [],
        "frames": [],
        "forms": [],
        "tables": tables,
        "truncated": truncated,
        "found_main": False,
        "quality_flags": flags,
        "_quality": quality,
    }


def _resolve_text_format_quality(result: dict[str, object], content_type: str) -> str:
    """Resolve quality from text format result dict."""
    return cast(str, result.get("_quality", "failed"))
