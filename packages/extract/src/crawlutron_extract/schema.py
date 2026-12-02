"""Schema-driven CSS-selector field extraction from HTML.

Defines FieldSpec, Schema, extract_records(); declares lxml, pdfminer, safe-url.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import assert_never

from crawlutron_extract.css_match import find_all_any
from crawlutron_extract.css_select import (
    SelectorChain,
    SelectorError,
    parse_selector_list,
)
from crawlutron_extract.html_dom import DOMNode, build_dom
from crawlutron_extract.html_text import render_markdown
from crawlutron_extract.limits import ExtractLimits
from crawlutron_extract.models import Extraction, Quality
from safe_url import HostPolicy, admit_or_none

#: One parsed selector chain, taken from the parser so the two cannot drift.
_Chain = SelectorChain


class FieldKind(StrEnum):
    """Closed vocabulary of field kinds."""

    TEXT = "text"
    MARKDOWN = "markdown"
    ATTR = "attr"
    LINK = "link"
    NUMBER = "number"
    INTEGER = "integer"


@dataclass(frozen=True)
class FieldSpec:
    """Declaration of a single extracted field."""

    name: str
    selector: str
    kind: FieldKind = FieldKind.TEXT
    attribute: str | None = None
    required: bool = False
    many: bool = False


@dataclass(frozen=True)
class Schema:
    """Schema for record-based extraction.

    record selector, fields; None record means the whole document.
    """

    record: str | None
    fields: tuple[FieldSpec, ...]

    def __post_init__(self) -> None:
        """Refuse duplicate field names at construction, naming both fields."""
        seen: set[str] = set()
        for field in self.fields:
            if field.name in seen:
                raise ValueError(f"Duplicate field name {field.name!r} in schema")
            seen.add(field.name)


def _resolve_url(base_url: str | None, href: str, policy: HostPolicy) -> str | None:
    """Resolve a possibly-relative href against the document base URL."""
    if not href:
        return None
    from urllib.parse import urljoin

    resolved = urljoin(base_url, href) if base_url is not None else href
    admitted = admit_or_none(resolved, policy=policy)
    return admitted.raw if admitted is not None else None


def _find_base_href(node: DOMNode) -> str | None:
    """Return the first document ``<base href>`` value, if any."""
    if node.tag == "base":
        return node.get_attribute("href")
    for child in node.children:
        href = _find_base_href(child)
        if href is not None:
            return href
    return None


def _coerce_number(value: str) -> float | None:
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def _coerce_integer(value: str) -> int | None:
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _extract_field_value(
    node,
    field: FieldSpec,
    base_url: str | None,
    policy: HostPolicy,
) -> object | None:
    """Extract a single field value from a matched node."""
    if field.kind == FieldKind.TEXT:
        return node.get_text()
    elif field.kind == FieldKind.MARKDOWN:
        return render_markdown(node)
    elif field.kind == FieldKind.ATTR:
        return node.get_attribute(field.attribute)
    elif field.kind == FieldKind.LINK:
        href = node.get_attribute(field.attribute or "href")
        if href is None:
            return None
        resolved = _resolve_url(base_url, href, policy)
        if resolved is None:
            return None
        admitted = admit_or_none(resolved, policy=policy)
        return str(admitted) if admitted is not None else None
    elif field.kind == FieldKind.NUMBER:
        return _coerce_number(node.get_text())
    elif field.kind == FieldKind.INTEGER:
        return _coerce_integer(node.get_text())
    assert_never(field.kind)


def _selector_chains(selector: str) -> list[_Chain]:
    """Every declared selector chain; an empty declaration is refused, never dropped."""
    chains = parse_selector_list(selector)
    if not chains:
        raise SelectorError("empty selector declaration", selector)
    return chains


def _parse_schema_selectors(schema: Schema) -> tuple[list[_Chain] | None, list[list[_Chain]]]:
    """Parse and validate every declared selector; raise SelectorError on invalid."""
    if schema.record is not None:
        record_selector_chains = _selector_chains(schema.record)
    else:
        record_selector_chains = None
    field_selector_chains = [_selector_chains(field.selector) for field in schema.fields]
    return record_selector_chains, field_selector_chains


def _process_record_fields(
    record_node,
    field_selector_chains: list[list[_Chain]],
    schema: Schema,
    limits: ExtractLimits,
    document_base,
    policy,
) -> tuple[dict, int, bool, bool]:
    """Extract one record's fields; return (record, fields_added, fields_truncated, required_missing)."""
    record: dict[str, object] = {}
    fields_added = 0
    fields_truncated = False
    schema_required_missing = False

    for field_idx, field in enumerate(schema.fields):
        if fields_added >= limits.max_fields_per_record:
            fields_truncated = True
            break
        matches = find_all_any(record_node, field_selector_chains[field_idx])

        if not matches:
            if field.required:
                schema_required_missing = True
            continue

        target_nodes = matches if field.many else [matches[0]]

        values: list[object] = []
        if len(target_nodes) > limits.max_fields_per_record:
            fields_truncated = True
        for node in target_nodes[: limits.max_fields_per_record]:
            value = _extract_field_value(node, field, document_base, policy)
            if value is not None:
                values.append(value)

        if values:
            if field.many:
                record[field.name] = tuple(values)
            else:
                record[field.name] = values[0]
            fields_added += 1
        elif field.required:
            schema_required_missing = True

    return record, fields_added, fields_truncated, schema_required_missing


def _process_records(
    record_nodes,
    field_selector_chains: list[list[_Chain]],
    schema: Schema,
    limits: ExtractLimits,
    document_base,
    policy,
) -> tuple[list[dict], bool, bool, bool]:
    """Process all record nodes; return (records, records_truncated, fields_truncated, required_missing)."""
    records: list[dict] = []
    records_truncated = False
    fields_truncated = False
    schema_required_missing = False

    for record_node in record_nodes:
        if len(records) >= limits.max_records:
            records_truncated = True
            break
        record, fields_added, ft, srm = _process_record_fields(
            record_node, field_selector_chains, schema, limits, document_base, policy
        )
        fields_truncated = fields_truncated or ft
        schema_required_missing = schema_required_missing or srm
        if fields_added > 0:
            records.append(record)

    return records, records_truncated, fields_truncated, schema_required_missing


def _records_quality_flags(
    records: list[dict],
    schema_required_missing: bool,
    records_truncated: bool,
    fields_truncated: bool,
    url: str | None,
) -> tuple[Quality, list[str], bool, dict[str, str]]:
    """Compute quality, flags, truncated, and metadata from record extraction results."""
    quality = Quality.MEDIUM if records else Quality.LOW
    flags: list[str] = []
    if schema_required_missing:
        flags.append("schema_required_missing")
    if records_truncated:
        flags.append("records_truncated")
    if fields_truncated:
        flags.append("fields_truncated")
    metadata = {"content_type": "text/html", "url": url} if url else {"content_type": "text/html"}
    return quality, flags, records_truncated or fields_truncated, metadata


def extract_records(
    html: str | bytes,
    schema: Schema,
    *,
    url: str | None = None,
    limits: ExtractLimits | None = None,
) -> Extraction:
    """Extract structured records from HTML using a schema.

    Bounded, deterministic, never raises. Returns an Extraction with
    records populated and appropriate quality/flags.
    """
    if limits is None:
        limits = ExtractLimits()

    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")

    dom, _ = build_dom(html, limits.max_dom_nodes, limits.max_dom_depth)
    if dom is None:
        return Extraction(
            quality=Quality.FAILED,
            flags=["schema_dom_cap"],
            truncated=True,
        )

    try:
        record_selector_chains, field_selector_chains = _parse_schema_selectors(schema)
    except SelectorError:
        return Extraction(
            quality=Quality.FAILED,
            flags=["selector_invalid"],
            truncated=False,
        )

    if record_selector_chains is None:
        record_nodes = [dom]
    else:
        record_nodes = find_all_any(dom, record_selector_chains)

    policy = HostPolicy.unrestricted()
    base_href = _find_base_href(dom)
    document_base = _resolve_url(url, base_href, policy) if base_href else url

    records, records_truncated, fields_truncated, schema_required_missing = _process_records(
        record_nodes, field_selector_chains, schema, limits, document_base, policy
    )

    quality, flags, truncated, metadata = _records_quality_flags(
        records, schema_required_missing, records_truncated, fields_truncated, url
    )

    return Extraction(
        quality=quality,
        flags=flags,
        truncated=truncated,
        records=tuple(records),
        metadata=metadata,
    )
