"""The service JSON sink owns redaction for EVERY field it writes: ``message``
(httpx/uvicorn lines included), extras at any depth, and values ``json_default``
renders. One door, applied once, so no call site has to pre-redact.
"""

from __future__ import annotations

import json
import logging

import httpx

from tests._log_sink import last_record

_CREDENTIAL_URL = "http://alice:hunter2@127.0.0.1:8000/page?token=SEKRET123"


def _record(service_sink, message: str, **extra: object) -> dict[str, object]:
    """Log one record through the root sink and return its rendered JSON line."""
    logging.getLogger("crawlutron.test").warning(message, extra=extra or None)
    return last_record(service_sink)


def test_the_httpx_request_line_is_masked_in_message(service_sink):
    """A real httpx GET logs its URL with userinfo and query token; both are masked."""
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with httpx.Client(transport=transport) as client:
        client.get(_CREDENTIAL_URL)

    record = last_record(service_sink)
    assert record["logger"] == "httpx"
    message = str(record["message"])
    assert "hunter2" not in message
    assert "SEKRET123" not in message
    assert "[REDACTED]@127.0.0.1:8000" in message


def test_the_uvicorn_access_line_masks_its_query(service_sink):
    """uvicorn.access renders path+query with no scheme; the query value is masked."""
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d',
        "127.0.0.1:9",
        "GET",
        "/page?token=SEKRET123",
        "1.1",
        200,
    )
    message = str(last_record(service_sink)["message"])
    assert "SEKRET123" not in message
    assert "/page?token=[REDACTED]" in message


def test_an_extra_url_is_masked(service_sink):
    """A raw URL handed to ``extra`` is masked by the sink, not by the caller."""
    record = _record(service_sink, "fetch_failed", url=_CREDENTIAL_URL)
    assert "hunter2" not in str(record["url"])
    assert "SEKRET123" not in str(record["url"])


def test_a_nested_extra_url_is_masked_at_depth(service_sink):
    """Recursion reaches a URL inside a nested dict."""
    record = _record(service_sink, "fetch_failed", nested={"u": _CREDENTIAL_URL})
    nested = record["nested"]
    assert isinstance(nested, dict)
    assert "hunter2" not in str(nested["u"])


def test_a_url_inside_an_extra_list_is_masked(service_sink):
    """Recursion reaches a URL inside a list of strings."""
    record = _record(service_sink, "fetch_failed", items=["ok", _CREDENTIAL_URL])
    items = record["items"]
    assert isinstance(items, list)
    assert "SEKRET123" not in str(items[1])


def test_an_exception_extra_masks_its_own_string(service_sink):
    """``json_default`` renders an Exception via str(); the sink masks that too."""
    record = _record(service_sink, "fetch_failed", boom=OSError(f"fetch {_CREDENTIAL_URL}"))
    assert "hunter2" not in json.dumps(record)
    assert "SEKRET123" not in json.dumps(record)


def test_plain_text_without_a_url_is_byte_identical(service_sink):
    """The door must not mangle ordinary prose."""
    record = _record(service_sink, "processed 42 pages", note="all good, 7 hosts")
    assert record["message"] == "processed 42 pages"
    assert record["note"] == "all good, 7 hosts"


def test_a_long_traceback_still_renders_in_full(service_sink):
    """Fifty frames survive: line structure, file:line and the final exception line."""

    def frame(depth: int) -> None:
        if depth:
            frame(depth - 1)
            return
        raise ValueError("deep failure")

    try:
        frame(50)
    except ValueError:
        logging.getLogger("crawlutron.test").exception("deep_failed")

    rendered = str(last_record(service_sink)["exception"])
    lines = rendered.splitlines()
    assert lines[0] == "Traceback (most recent call last):"
    assert lines[-1] == "ValueError: deep failure"
    assert "[Previous line repeated 47 more times]" in rendered


def test_a_large_message_and_extras_are_still_redacted(service_sink):
    """A 2 KB message plus five extras keeps its length and loses only the secret."""
    body = ("processed page " + "x" * 40 + " ") * 40
    extras = {f"field{index}": f"{body}?token=SEKRET123" for index in range(5)}
    record = _record(service_sink, f"{body}{_CREDENTIAL_URL}", **extras)

    message = str(record["message"])
    assert len(message) >= 2000
    assert "hunter2" not in message
    assert "SEKRET123" not in message
    assert body in message
    fields = [record[f"field{index}"] for index in range(5)]
    assert all("SEKRET123" not in str(value) for value in fields)
