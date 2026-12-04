"""Structured-logging sink invariants: the JSON formatter must attach where every
logger can reach it (the root), so ``extra`` survives and INFO events are not
dropped; the doc worker suppresses pdfminer chatter at its source.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import logging

import pytest

from crawlutron.models.credential import Credential
from crawlutron.runtime.logging_config import configure_service_logging
from crawlutron.safety.json_safe import json_default
from crawlutron_rest.api.exceptions import http_exception_handler
from tests._asgi_request import make_request
from tests.chokepoint_paths import REPO_ROOT


@pytest.fixture
def service_sink(tmp_path):
    """Attach service logging to a rotating JSONL file for one test.

    Returns the path; root state is restored afterwards so the added handlers
    never leak into later tests.
    """
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    log_file = tmp_path / "service.jsonl"
    root.handlers[:] = []
    try:
        configure_service_logging(service_name="crawlutron", log_level="info", log_file_path=str(log_file))
        yield log_file
    finally:
        for handler in root.handlers:
            with contextlib.suppress(Exception):
                handler.close()
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def _last_record(log_file):
    lines = [line for line in log_file.read_text().splitlines() if line.strip()]
    assert lines, "no record reached the JSONL sink"
    return json.loads(lines[-1])


def test_module_logger_extras_serialize_to_json(service_sink):
    """Module loggers (app.*) must emit extras as JSON fields, not bare text."""
    logging.getLogger("crawlutron.transport.http").warning(
        "http_strategy_result_error", extra={"error_code": "boom", "error_detail": "bad"}
    )
    record = _last_record(service_sink)
    assert record["message"] == "http_strategy_result_error"
    assert record["error_code"] == "boom"
    assert record["error_detail"] == "bad"
    assert record["service"] == "crawlutron"
    assert record["level"] == "WARNING"


def test_info_records_from_app_loggers_reach_the_sink(service_sink):
    """INFO-level service events must not be dropped on the way out."""
    logging.getLogger("crawlutron.service.job_runner").info("job_submitted")
    assert _last_record(service_sink)["message"] == "job_submitted"


def test_third_party_loggers_route_through_the_json_sink(service_sink):
    """Third-party namespaces inherit the same sink via root propagation."""
    logging.getLogger("pdfminer").warning("noise")
    assert _last_record(service_sink)["message"] == "noise"


def test_uvicorn_loggers_route_through_the_service_sink():
    """The shipped uvicorn log config routes uvicorn's loggers through the sink:
    uvicorn applies its config in ``Config.__init__`` before the app is imported, so
    the config is asserted the same way uvicorn applies it -- via ``dictConfig``.
    """
    import io
    import logging.config

    config_path = REPO_ROOT / "uvicorn-log-config.json"
    config = json.loads(config_path.read_text())
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    try:
        logging.config.dictConfig(config)
        stream_handlers = [
            handler
            for handler in root.handlers
            if isinstance(handler, logging.StreamHandler)
            and not isinstance(handler, logging.handlers.RotatingFileHandler)
        ]
        assert len(stream_handlers) == 1, "the config must install exactly one stream sink"
        capture = io.StringIO()
        stream_handlers[0].stream = capture
        logging.getLogger("uvicorn.error").warning("uvicorn_started")
        record = json.loads(capture.getvalue().splitlines()[-1])
    finally:
        root.handlers[:] = saved_handlers

    assert record["logger"] == "uvicorn.error"
    assert record["message"] == "uvicorn_started"
    assert record["service"] == "crawlutron"


def test_native_extra_renders_identically(service_sink):
    """A natively serializable extra keeps its exact wire shape."""
    logging.getLogger("crawlutron").warning("native", extra={"count": 3})
    record = _last_record(service_sink)
    assert record["count"] == 3
    assert record["message"] == "native"


def test_non_native_extra_renders_through_the_chokepoint(service_sink):
    """A non-native extra is serialized once by json_default, not repr-probed twice."""
    stamp = datetime.datetime(2024, 1, 2, 3, 4, 5)
    logging.getLogger("crawlutron").warning("stamped", extra={"stamp": stamp})
    assert _last_record(service_sink)["stamp"] == "2024-01-02T03:04:05"


def test_secret_extra_stays_masked():
    """The single fallback is itself a redaction door for secret-bearing values."""
    secret = Credential(kind="bearer", token="supersecret123")

    rendered = json.dumps({"credential": secret}, default=json_default)

    assert "supersecret123" not in rendered
    assert "[REDACTED]" in rendered


_CREDENTIAL_URL = "https://user:hunter2@host/x"


def _logged_exception(log_file, exc: BaseException) -> str:
    """Raise ``exc`` through the idiomatic door; return its rendered exception field."""
    try:
        raise exc
    except type(exc):
        logging.getLogger("crawlutron.test").exception("probe_failed")
    field = _last_record(log_file)["exception"]
    assert isinstance(field, str)
    return field


def test_exception_userinfo_is_masked(service_sink):
    """A credential URL inside an exception never reaches the JSON exception field."""
    rendered = _logged_exception(service_sink, ValueError(f"fetch failed for {_CREDENTIAL_URL}"))

    assert "hunter2" not in rendered
    assert "[REDACTED]@host" in rendered


def test_exception_secret_query_value_is_masked(service_sink):
    """A secret-named query value inside an exception is masked."""
    rendered = _logged_exception(service_sink, OSError("fetch failed for https://host/x?token=abc123"))

    assert "abc123" not in rendered
    assert "token=[REDACTED]" in rendered


def test_exception_url_path_secret_stays_visible_today(service_sink):
    """Pinned today's behaviour: the shared door cannot classify a PATH secret.

    Path vocabulary is unbounded, so this pins the gap rather than masking it.
    """
    rendered = _logged_exception(service_sink, OSError("fetch failed for https://host/sk_live_abc123"))

    assert "/sk_live_abc123" in rendered


def test_plain_traceback_renders_in_full(service_sink):
    """No secret: newlines, file:line and the exception type all survive."""
    rendered = _logged_exception(service_sink, KeyError("missing-key"))
    lines = rendered.splitlines()

    assert lines[0] == "Traceback (most recent call last):"
    assert 'File "' in lines[1]
    assert "line " in lines[1]
    assert lines[-1] == "KeyError: 'missing-key'"


async def test_the_rest_unhandled_error_door_logs_a_masked_traceback(service_sink):
    """The production 500 door logs a full traceback with its credentials masked."""
    request = make_request([{"type": "http.request", "body": b"", "more_body": False}])
    try:
        raise ValueError(f"boom {_CREDENTIAL_URL}")
    except ValueError as exc:
        response = await http_exception_handler(request, exc)

    record = _last_record(service_sink)
    assert response.status_code == 500
    assert record["message"] == "unhandled_request_error"
    assert "Traceback (most recent call last):" in record["exception"]
    assert "hunter2" not in record["exception"]
