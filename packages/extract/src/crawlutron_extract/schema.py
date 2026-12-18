"""Schema-driven CSS-selector field extraction from HTML.

Defines FieldSpec, Schema, extract_records(); declares lxml, pdfminer, safe-url.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import assert_never

from crawlutron_extract._html_common import resolve_or_admit
from crawlutron_extract.css_match import find_all_any
from crawlutron_extract.css_select import (
    SelectorChain,
    SelectorError,
    parse_selector_list,
)
from crawlutron_extract.html_dom import DOMNode, build_dom
from crawlutron_extract.html_text import render_markdown
from crawlutron_extract.limits import ExtractLimits, apply_caps, cap_attr
from crawlutron_extract.models import Extraction, Quality
from crawlutron_extract.url_carrier import (
    DOCUMENT_ATTRIBUTES,
    URL_ATTRIBUTES,
    caller_visible_url,
)
from safe_url import HostPolicy, admit_or_none
from safe_url.url_redaction import mask_urls_for_display

#: One parsed selector chain, taken from the parser so the two cannot drift.
_Chain = SelectorChain
#: Flag on a schema ATTR field whose value hit max_attr_chars.
ATTR_CAPPED_FLAG = "attr_capped"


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
    """Resolve a possibly-relative href against the document base URL, admitted
    through the host policy before it is returned."""
    if not href:
        return None
    if href.startswith(("http://", "https://")):
        admitted = resolve_or_admit(href, None, policy)
    elif base_url is None:
        return None
    else:
        admitted = resolve_or_admit(href, base_url, policy)
    return admitted._raw if admitted is not None else None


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


class _ValueBudget:
    """One extraction-wide character budget shared by every schema field value."""

    def __init__(self, limit: int) -> None:
        self.remaining = max(0, limit)
        self.exhausted = False

    def is_exhausted(self) -> bool:
        """Whether a value was cut or dropped by budget exhaustion."""
        return self.exhausted

    def allow(self, flag: str | None, cap_flags: list[str]) -> bool:
        """Admit a value only while budget remains; mark exhaustion once."""
        if self.exhausted:
            return False
        if self.remaining > 0:
            return True
        self.exhausted = True
        self._flag(flag, cap_flags)
        return False

    def charge(self, value: str, flag: str | None, cap_flags: list[str]) -> str | None:
        """Retain ``value`` within remaining characters, charging its length."""
        if not value:
            return value
        if not self.allow(flag, cap_flags):
            return None
        if len(value) > self.remaining:
            value = value[: self.remaining]
            self.remaining = 0
            self.exhausted = True
            self._flag(flag, cap_flags)
            return value
        self.remaining -= len(value)
        return value

    def charge_length(self, length: int, flag: str | None, cap_flags: list[str]) -> bool:
        """Charge a non-string retained value's textual length to the budget."""
        if length <= 0:
            return True
        if not self.allow(flag, cap_flags):
            return False
        if length > self.remaining:
            self.remaining = 0
            self.exhausted = True
            self._flag(flag, cap_flags)
            return False
        self.remaining -= length
        return True

    def _flag(self, flag: str | None, cap_flags: list[str]) -> None:
        if flag is not None and flag not in cap_flags:
            cap_flags.append(flag)


def _budget_flag(kind: FieldKind) -> str | None:
    """The cap flag a kind reports when the shared value budget cuts it."""
    if kind in (FieldKind.TEXT, FieldKind.LINK):
        return "text_capped"
    if kind is FieldKind.MARKDOWN:
        return "markdown_capped"
    if kind is FieldKind.ATTR:
        return ATTR_CAPPED_FLAG
    return None


def _attr_field_value(
    node,
    field: FieldSpec,
    limits: ExtractLimits,
    budget: _ValueBudget,
    flag: str | None,
    cap_flags: list[str],
) -> str | None:
    """Extract one masked/capped ATTR field value within the shared budget."""
    value = node.get_attribute(field.attribute)
    if value is None:
        return None
    if not budget.allow(flag, cap_flags):
        return None
    if field.attribute in URL_ATTRIBUTES:
        value = caller_visible_url(value)
    elif field.attribute in DOCUMENT_ATTRIBUTES:
        value = mask_urls_for_display(value, keep_fragment=True)
    if len(value) > limits.max_attr_chars:
        value = cap_attr(value, limits)
        if ATTR_CAPPED_FLAG not in cap_flags:
            cap_flags.append(ATTR_CAPPED_FLAG)
    return budget.charge(value, flag, cap_flags)


def _link_field_value(
    node,
    field: FieldSpec,
    base_url: str | None,
    policy: HostPolicy,
    budget: _ValueBudget,
    flag: str | None,
    cap_flags: list[str],
) -> str | None:
    """Extract one admitted LINK field value within the shared budget."""
    href = node.get_attribute(field.attribute or "href")
    if href is None:
        return None
    if not budget.allow(flag, cap_flags):
        return None
    resolved = _resolve_url(base_url, href, HostPolicy.unrestricted())
    if resolved is None:
        return None
    admitted = admit_or_none(resolved, policy=policy)
    if admitted is None:
        return None
    return budget.charge(caller_visible_url(str(admitted)), flag, cap_flags)


def _extract_field_value(
    node,
    field: FieldSpec,
    base_url: str | None,
    policy: HostPolicy,
    limits: ExtractLimits,
    budget: _ValueBudget,
    cap_flags: list[str],
) -> object | None:
    """Extract a single field value from a matched node within the shared budget."""
    flag = _budget_flag(field.kind)
    if field.kind == FieldKind.TEXT:
        if not budget.allow(flag, cap_flags):
            return None
        value, _truncated = apply_caps(node.get_text(), limits, cap_flags)
        return budget.charge(value, flag, cap_flags)
    elif field.kind == FieldKind.MARKDOWN:
        if not budget.allow(flag, cap_flags):
            return None
        return budget.charge(render_markdown(node, limits, cap_flags), flag, cap_flags)
    elif field.kind == FieldKind.ATTR:
        return _attr_field_value(node, field, limits, budget, flag, cap_flags)
    elif field.kind == FieldKind.LINK:
        return _link_field_value(node, field, base_url, policy, budget, flag, cap_flags)
    elif field.kind == FieldKind.NUMBER:
        if budget.is_exhausted():
            return None
        number = _coerce_number(node.get_text())
        if number is None:
            return None
        return number if budget.charge_length(len(str(number)), flag, cap_flags) else None
    elif field.kind == FieldKind.INTEGER:
        if budget.is_exhausted():
            return None
        integer = _coerce_integer(node.get_text())
        if integer is None:
            return None
        return integer if budget.charge_length(len(str(integer)), flag, cap_flags) else None
    assert_never(field.kind)


def _selector_chains(selector: str) -> list[_Chain]:
    """Every declared selector chain; an empty declaration is refused, never dropped."""
    chains = parse_selector_list(selector)
    if not chains:
        raise SelectorError("empty selector declaration", selector)
    return chains


def _parse_selector_chains(schema: Schema) -> tuple[list[_Chain] | None, list[list[_Chain]]]:
    """Parse and validate every declared selector; raise SelectorError on a bad one."""
    record_selector_chains: list[_Chain] | None = None
    if schema.record is not None:
        record_selector_chains = _selector_chains(schema.record)
    field_selector_chains = [_selector_chains(field.selector) for field in schema.fields]
    return record_selector_chains, field_selector_chains


def _extract_fields(
    record_node: DOMNode,
    fields: tuple[FieldSpec, ...],
    field_selector_chains: list[list[_Chain]],
    limits: ExtractLimits,
    document_base: str | None,
    policy: HostPolicy,
    budget: _ValueBudget,
    cap_flags: list[str],
) -> tuple[dict, int, bool, bool]:
    """Extract one record's fields; returns (record, fields_added, fields_truncated, required_missing)."""
    record: dict = {}
    fields_added = 0
    fields_truncated = False
    required_missing = False
    for field_idx, field in enumerate(fields):
        if fields_added >= limits.max_fields_per_record:
            fields_truncated = True
            break
        if budget.is_exhausted():
            fields_truncated = True
            break
        matches = find_all_any(record_node, field_selector_chains[field_idx])
        if not matches:
            if field.required:
                required_missing = True
            continue
        target_nodes = matches if field.many else [matches[0]]
        if len(target_nodes) > limits.max_fields_per_record:
            fields_truncated = True
        values: list = []
        for node in target_nodes[: limits.max_fields_per_record]:
            if budget.is_exhausted():
                fields_truncated = True
                break
            value = _extract_field_value(node, field, document_base, policy, limits, budget, cap_flags)
            if value is not None:
                values.append(value)
        if budget.is_exhausted():
            fields_truncated = True
        if values:
            if field.many:
                record[field.name] = tuple(values)
            else:
                record[field.name] = values[0]
            fields_added += 1
        elif field.required:
            required_missing = True
        if budget.is_exhausted():
            fields_truncated = True
            break
    return record, fields_added, fields_truncated, required_missing


def _collect_records(
    record_nodes: list[DOMNode],
    policy: HostPolicy,
    document_base: str | None,
    limits: ExtractLimits,
    field_selector_chains: list[list[_Chain]],
    fields: tuple[FieldSpec, ...],
    budget: _ValueBudget,
    cap_flags: list[str],
) -> tuple[list, bool, bool, bool]:
    """Collect extraction records across record nodes."""
    records: list = []
    records_truncated = False
    fields_truncated = False
    schema_required_missing = False
    for record_node in record_nodes:
        if len(records) >= limits.max_records:
            records_truncated = True
            break
        if budget.is_exhausted():
            fields_truncated = True
            break
        record, fields_added, truncated, req_missing = _extract_fields(
            record_node, fields, field_selector_chains, limits, document_base, policy, budget, cap_flags
        )
        fields_truncated = fields_truncated or truncated
        schema_required_missing = schema_required_missing or req_missing
        if fields_added > 0:
            records.append(record)
        if budget.is_exhausted():
            fields_truncated = True
            break
    return records, records_truncated, fields_truncated, schema_required_missing


def _records_extraction(
    records: list,
    records_truncated: bool,
    fields_truncated: bool,
    schema_required_missing: bool,
    value_withheld: bool,
    cap_flags: list[str],
    url: str | None,
) -> Extraction:
    """Build the schema Extraction with truthful flags and truncation."""
    quality = Quality.MEDIUM if records else Quality.LOW
    flags: list[str] = []
    if value_withheld:
        flags.append("secret_value_withheld")
    if schema_required_missing:
        flags.append("schema_required_missing")
    if records_truncated:
        flags.append("records_truncated")
    if fields_truncated:
        flags.append("fields_truncated")
    flags.extend(flag for flag in cap_flags if flag not in flags)
    return Extraction(
        quality=quality,
        flags=flags,
        truncated=records_truncated or fields_truncated or bool(cap_flags),
        records=tuple(records),
        metadata={"content_type": "text/html", "url": url} if url else {"content_type": "text/html"},
    )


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
    dom, _, value_withheld = build_dom(html, limits.max_dom_nodes, limits.max_dom_depth)
    if dom is None:
        return Extraction(quality=Quality.FAILED, flags=["schema_dom_cap"], truncated=True)
    try:
        record_selector_chains, field_selector_chains = _parse_selector_chains(schema)
    except SelectorError:
        return Extraction(quality=Quality.FAILED, flags=["selector_invalid"], truncated=False)
    if record_selector_chains is None:
        record_nodes = [dom]
    else:
        record_nodes = find_all_any(dom, record_selector_chains)
    policy = HostPolicy.unrestricted()
    base_href = _find_base_href(dom)
    document_base = _resolve_url(url, base_href, HostPolicy.unrestricted()) if base_href else url
    cap_flags: list[str] = []
    budget = _ValueBudget(limits.max_text_chars)
    records, records_truncated, fields_truncated, schema_required_missing = _collect_records(
        record_nodes,
        policy,
        document_base,
        limits,
        field_selector_chains,
        schema.fields,
        budget,
        cap_flags,
    )
    return _records_extraction(
        records, records_truncated, fields_truncated, schema_required_missing, value_withheld, cap_flags, url
    )
