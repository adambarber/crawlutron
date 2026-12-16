"""Shared probes for the HTML form value tests: one control at a time."""

from __future__ import annotations

import json

from crawlutron_extract import Extraction, extract


def field_from_html(html: bytes) -> dict[str, str]:
    """The first field of the first form in ``html``."""
    return extract(html, "text/html").forms[0]["fields"][0]


def srcdoc_iframe(inner: bytes) -> bytes:
    """One outer iframe whose srcdoc carries the escaped ``inner`` markup."""
    escaped = (
        inner.replace(b"&", b"&amp;").replace(b'"', b"&quot;").replace(b"<", b"&lt;").replace(b">", b"&gt;")
    )
    return b'<iframe srcdoc="' + escaped + b'"></iframe>'


def assert_one_form_action(html: bytes, action: str) -> Extraction:
    result = extract(html, "text/html")
    assert len(result.forms) == 1
    assert result.forms[0]["action"] == action
    return result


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
