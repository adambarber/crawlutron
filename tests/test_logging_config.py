"""Structured-logging sink invariants: the JSON formatter must attach where every
logger can reach it (the root), so ``extra`` survives and INFO events are not
dropped; the doc worker suppresses pdfminer chatter at its source.
"""

from __future__ import annotations

import datetime
import json
import logging
import sys
from dataclasses import fields

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.credential import Credential
from crawlutron.safety.json_safe import json_default
from crawlutron_rest.api.exceptions import http_exception_handler
from tests._asgi_request import make_request
from tests._log_sink import last_record, service_json_sink, sink_text
from tests.chokepoint_paths import REPO_ROOT


@pytest.fixture
def service_sink(tmp_path):
    """Attach service logging to a rotating JSONL file for one test.

    Returns the path; root state is restored afterwards so the added handlers
    never leak into later tests.
    """
    with service_json_sink(tmp_path / "service.jsonl") as log_file:
        yield log_file


def _warn_http_error() -> None:
    logging.getLogger("crawlutron.transport.http").warning(
        "http_strategy_result_error", extra={"error_code": "boom", "error_detail": "bad"}
    )


def test_module_logger_extras_serialize_to_json(service_sink):
    """Module loggers (app.*) must emit extras as JSON fields, not bare text."""
    _warn_http_error()
    record = last_record(service_sink)
    assert record["message"] == "http_strategy_result_error"
    assert record["error_code"] == "boom"
    assert record["error_detail"] == "bad"
    assert record["service"] == "crawlutron"
    assert record["level"] == "WARNING"


def test_info_records_from_app_loggers_reach_the_sink(service_sink):
    """INFO-level service events must not be dropped on the way out."""
    logging.getLogger("crawlutron.service.job_runner").info("job_submitted")
    assert last_record(service_sink)["message"] == "job_submitted"


def test_third_party_loggers_route_through_the_json_sink(service_sink):
    """Third-party namespaces inherit the same sink via root propagation."""
    logging.getLogger("pdfminer").warning("noise")
    assert last_record(service_sink)["message"] == "noise"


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
    record = last_record(service_sink)
    assert record["count"] == 3
    assert record["message"] == "native"


def test_non_native_extra_renders_through_the_chokepoint(service_sink):
    """A non-native extra is serialized once by json_default, not repr-probed twice."""
    stamp = datetime.datetime(2024, 1, 2, 3, 4, 5)
    logging.getLogger("crawlutron").warning("stamped", extra={"stamp": stamp})
    assert last_record(service_sink)["stamp"] == "2024-01-02T03:04:05"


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
    field = last_record(log_file)["exception"]
    assert isinstance(field, str)
    return field


def test_exception_encoded_and_entity_userinfo_is_masked(service_sink):
    """Encoded/entity authority and path userinfo fail closed in the exception field."""
    for url in (
        "https://user%3ASECVAL9%40host/x",
        "https://u%3Ap%40h/x",
        "https://e.test/u%3Av%40h/x",
        "https://user&colon;SECVAL9&commat;host/x",
    ):
        rendered = _logged_exception(service_sink, ValueError(f"fetch failed for {url}"))
        assert rendered.splitlines()[-1] == "ValueError: fetch failed for [REDACTED]"


def test_exception_userinfo_is_masked(service_sink):
    """A credential URL inside an exception never reaches the JSON exception field."""
    rendered = _logged_exception(service_sink, ValueError(f"fetch failed for {_CREDENTIAL_URL}"))

    assert rendered.splitlines()[-1] == "ValueError: fetch failed for [REDACTED]"


def test_exception_secret_query_value_is_masked(service_sink):
    """A secret-named query value inside an exception is masked."""
    rendered = _logged_exception(service_sink, OSError("fetch failed for https://host/x?token=abc123"))

    assert rendered.splitlines()[-1] == "OSError: fetch failed for [REDACTED]"


def test_exception_url_path_secret_stays_visible_while_secret_tokens_mask(service_sink):
    """Path words without a secret name stay visible; free-text secret fields mask."""
    path_url = "fetch failed for https://host/sk_live_abc123"
    assert "/sk_live_abc123" in _logged_exception(service_sink, OSError(path_url))

    assert "abc123" not in _logged_exception(service_sink, OSError("retry token=abc123"))

    raised = OSError("fetch failed")
    raised.__cause__ = ValueError("token=abc123")
    assert "abc123" not in _logged_exception(service_sink, raised)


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

    record = last_record(service_sink)
    assert response.status_code == 500
    assert record["message"] == "unhandled_request_error"
    assert "Traceback (most recent call last):" in str(record["traceback"])
    assert "hunter2" not in str(record["traceback"])


_LEAKY_URL = "https://alice:hunter2@127.0.0.1:63650/page?token=SEKRET123"
_SINK_LOGGER = "crawlutron.test.sink"


class _HostileStr:
    """A value whose only string form raises, like a broken third-party object."""

    __slots__ = ()

    def __str__(self) -> str:
        raise RuntimeError("hostile __str__")


def test_message_credential_url_is_masked(service_sink):
    """The real httpx INFO shape: userinfo and query token masked in ``message``."""
    logging.getLogger("httpx").info('HTTP Request: GET %s "HTTP/1.0 200 OK"', _LEAKY_URL)
    message = str(last_record(service_sink)["message"])

    assert "hunter2" not in message
    assert "SEKRET123" not in message
    assert message == 'HTTP Request: GET [REDACTED] "HTTP/1.0 200 OK"'


def test_extra_string_credential_url_is_masked(service_sink):
    """A credential URL passed as an extra string is masked at the sink."""
    logging.getLogger(_SINK_LOGGER).warning("fetched", extra={"url": _LEAKY_URL})
    rendered = str(last_record(service_sink)["url"])

    assert "hunter2" not in rendered
    assert rendered == "[REDACTED]"


def test_nested_dict_and_list_extras_are_masked(service_sink):
    """Credentials inside nested containers never reach the payload."""
    logging.getLogger(_SINK_LOGGER).warning(
        "batch", extra={"nested": {"url": _LEAKY_URL, "items": [_LEAKY_URL]}}
    )
    rendered = json.dumps(last_record(service_sink)["nested"])

    assert "hunter2" not in rendered
    assert rendered.count("[REDACTED]") == 2


def test_exception_extra_is_masked(service_sink):
    """An Exception passed through ``json_default`` has its ``str()`` masked."""
    logging.getLogger(_SINK_LOGGER).warning("failed", extra={"error": OSError(f"boom {_LEAKY_URL}")})
    rendered = str(last_record(service_sink)["error"])

    assert rendered == "OSError: boom [REDACTED]"


def test_self_referential_extra_renders_a_cycle_marker(service_sink):
    """A cyclic extra renders a marker instead of recursing forever."""
    cyclic: dict[str, object] = {"url": _LEAKY_URL}
    cyclic["self"] = cyclic
    logging.getLogger(_SINK_LOGGER).warning("cyclic", extra={"cyclic": cyclic})
    rendered = json.dumps(last_record(service_sink)["cyclic"])

    assert "<cycle>" in rendered
    assert "hunter2" not in rendered


def test_deeply_nested_extra_is_bounded(service_sink):
    """A chain deeper than the interpreter's stack budget stops at the depth cap."""
    deep: dict[str, object] = {"leaf": "unreachable-leaf"}
    for _ in range(sys.getrecursionlimit()):
        deep = {"down": deep}
    logging.getLogger(_SINK_LOGGER).warning("deep", extra={"deep": deep})
    rendered = json.dumps(last_record(service_sink)["deep"])

    assert "<depth-limit>" in rendered
    assert "unreachable-leaf" not in rendered


def test_hostile_str_extra_falls_back(service_sink):
    """An extra whose ``__str__`` raises renders a marker instead of breaking the sink."""
    logging.getLogger(_SINK_LOGGER).warning("hostile", extra={"hostile": _HostileStr()})

    assert last_record(service_sink)["hostile"] == "<unrenderable>"


def test_a_non_finite_extra_is_marked_and_its_record_still_lands(service_sink):
    """The sink contract: a float the strict door refuses (NaN, Infinity) is marked
    in place, at any depth, so the record and its sibling fields still land."""
    logging.getLogger(_SINK_LOGGER).warning(
        "nonfinite",
        extra={"q": float("nan"), "nested": {"r": [float("inf")]}, "kept": "yes"},
    )

    record = last_record(service_sink)
    assert record["q"] == "<non-finite>"
    assert record["nested"] == {"r": ["<non-finite>"]}
    assert record["kept"] == "yes"


def test_plain_record_is_unchanged(service_sink):
    """A record with no URL keeps today's exact fields, values and order."""
    _warn_http_error()
    record = last_record(service_sink)
    record.pop("timestamp")

    assert list(record) == [
        "level",
        "logger",
        "message",
        "taskName",
        "error_code",
        "error_detail",
        "service",
    ]
    assert record == {
        "level": "WARNING",
        "logger": "crawlutron.transport.http",
        "message": "http_strategy_result_error",
        "taskName": None,
        "error_code": "boom",
        "error_detail": "bad",
        "service": "crawlutron",
    }


# --- credential-named extras (#747): the shared opinion covers the declarations ---

#: Every settings field declared secret (``repr=False`` is the declaration).
_DECLARED_SECRET_FIELDS = [spec.name for spec in fields(CrawlerSettings) if not spec.repr]


def test_the_settings_declare_credentials_for_the_coverage_pin():
    """Guard the parametrization: an empty declaration list would collect zero tests."""
    assert _DECLARED_SECRET_FIELDS, "no settings field is declared secret: the coverage pin is vacuous"


@pytest.mark.parametrize("declared", _DECLARED_SECRET_FIELDS)
def test_every_declared_credential_setting_is_masked_in_an_extra(service_sink, declared):
    """The formatter's opinion covers every credential the settings declare.

    The input roster is the settings declaration, the verdict the formatter's.
    """
    secret = f"sekret-{declared}"
    logging.getLogger(_SINK_LOGGER).warning("declared", extra={declared: secret})

    record = last_record(service_sink)
    assert record[declared] == "[REDACTED]"
    assert secret not in sink_text(service_sink)


@pytest.mark.parametrize(
    "header",
    ["Authorization", "x-api-key", "X-Api-Key", "proxy-authorization", "set-cookie", "apiKey"],
)
def test_a_credential_header_spelling_is_masked_whatever_its_case_or_separator(service_sink, header):
    """Case, hyphen, underscore, camel hump and prefix spellings all reach the one opinion."""
    logging.getLogger(_SINK_LOGGER).warning("header", extra={header: "Bearer sekret-value"})

    assert "sekret-value" not in sink_text(service_sink)


def test_a_nested_credential_key_is_masked_at_every_depth(service_sink):
    """A credential key inside dict-in-list-in-dict is masked, not only the top level."""
    logging.getLogger(_SINK_LOGGER).warning(
        "nested", extra={"request": {"headers": [{"authorization": "Bearer sekret-value"}]}}
    )

    assert "sekret-value" not in json.dumps(last_record(service_sink))


def test_a_homoglyph_credential_key_is_masked(service_sink):
    """A non-ASCII lookalike of a credential name masks too: fail-closed, never a slip."""
    logging.getLogger(_SINK_LOGGER).warning("confusable", extra={"\u0430uthorization": "Bearer sekret-value"})

    assert "sekret-value" not in sink_text(service_sink)


def test_an_env_spelling_of_a_declared_credential_is_masked(service_sink):
    """The operator's environment spelling of a declared credential masks as well."""
    logging.getLogger(_SINK_LOGGER).warning("env", extra={"CRAWLUTRON_WEBHOOK_SECRET": "sekret-value"})

    assert "sekret-value" not in sink_text(service_sink)


def test_a_non_secret_name_containing_a_credential_word_keeps_its_value(service_sink):
    """Matching is segment-exact, never a substring: tokenizer/monkey/keynote are data."""
    logging.getLogger(_SINK_LOGGER).warning(
        "benign", extra={"tokenizer": "bert-base", "monkey": "business", "keynote": "opening"}
    )

    record = last_record(service_sink)
    assert record["tokenizer"] == "bert-base"
    assert record["monkey"] == "business"
    assert record["keynote"] == "opening"


def test_a_non_secret_value_naming_a_credential_word_is_kept(service_sink):
    """Redaction keys on the NAME, never the value: a credential word in data is data."""
    logging.getLogger(_SINK_LOGGER).warning(
        "benign", extra={"component": "tokenizer", "note": "the password was rotated"}
    )

    record = last_record(service_sink)
    assert record["component"] == "tokenizer"
    assert record["note"] == "the password was rotated"


def test_logging_the_settings_object_never_renders_a_secret(service_sink):
    """A settings snapshot in an extra must not put a credential in the JSONL sink."""
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_WEBHOOK_SECRET": "webhook-secret-value",
            "CRAWLUTRON_KEY_ADMIN_TOKEN": "admin-token-value",
            "CRAWLUTRON_TAVILY_API_KEY": "tavily-key-value",
        }
    )
    logging.getLogger("crawlutron").warning("settings_snapshot", extra={"settings": settings})
    sink = sink_text(service_sink)
    assert "webhook-secret-value" not in sink, "the webhook secret reached the log sink"
    assert "admin-token-value" not in sink, "the admin token reached the log sink"
    assert "tavily-key-value" not in sink, "the search key reached the log sink"
    assert "settings_snapshot" in sink
