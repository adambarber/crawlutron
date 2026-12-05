"""Shared probes for the HTML form value tests: one control at a time."""

from __future__ import annotations

import json

from crawlutron_extract import Extraction, extract


def field_from_html(html: bytes) -> dict[str, str]:
    """The first field of the first form in ``html``."""
    return extract(html, "text/html").forms[0]["fields"][0]


def carriers(result: Extraction) -> list[str]:
    """Every caller-visible string that could copy a control's value (#1940)."""
    return [
        result.text,
        result.markdown,
        json.dumps(result.metadata),
        json.dumps(result.flags),
        json.dumps(result.links, default=str),
        json.dumps(result.frames),
        json.dumps(result.forms),
        json.dumps(result.tables),
        json.dumps(result.records, default=str),
    ]
