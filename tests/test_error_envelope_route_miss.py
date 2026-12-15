"""The route-miss surface (#2320): an unknown path is expected, never an anomaly.

The 404 branch is decided before the envelope funnel, and the malformed-detail
warning that remains names its request.
"""

import asyncio
import json
import logging

from fastapi import HTTPException

from tests._error_requests import request_for
from tests._log_sink import records, service_json_sink


def _warning_records(log_file) -> list[dict[str, object]]:
    """Every malformed-detail record the sink caught for one request."""
    return [line for line in records(log_file) if line["message"] == "non_envelope_http_exception"]


async def test_unknown_route_miss_never_warns_the_malformed_detail_event(async_client, tmp_path):
    """RED (#2320): an unknown path answers the not_found envelope and the sink carries
    no malformed-detail record for it. Killer mutant: deciding the route miss AFTER the
    funnel call, which re-emits the warning the branch exists to remove.
    """
    log_file = tmp_path / "service.jsonl"
    with service_json_sink(log_file):
        resp = await async_client.get("/v1/definitely-not-a-route")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    warned = _warning_records(log_file)
    assert warned == [], warned


async def test_method_not_allowed_405_keeps_its_warning(async_client, tmp_path):
    """DISTINGUISH (#2320): a 405 on a known route is a malformed non-404 detail -- it
    stays loud, and its record names the request. Killer mutant: silencing the warning
    for every status instead of only the 404 route miss.
    """
    from crawlutron_rest.api.exceptions import MALFORMED_DETAIL_CODE

    log_file = tmp_path / "service.jsonl"
    with service_json_sink(log_file):
        resp = await async_client.post("/health")
    assert resp.status_code == 405
    assert resp.json()["code"] == MALFORMED_DETAIL_CODE
    (record,) = _warning_records(log_file)
    assert record["path"] == "/health"
    assert record["method"] == "POST"
    assert record["status_code"] == 405
    assert record["detail_type"] == "str"
    assert resp.json()["details"] == {"status_code": 405}


def test_malformed_detail_warning_names_path_and_method(tmp_path):
    """RED (#2320): the funnel's warning carries the redacted request path and method
    when it runs inside the handler. Killer mutant: the context fields dropped --
    status_code/detail_type alone is not the record the operator asked for.
    """
    from crawlutron_rest.api.exceptions import MALFORMED_DETAIL_CODE, http_exception_handler

    exc = HTTPException(status_code=418, detail="I'm a teapot")
    log_file = tmp_path / "service.jsonl"
    with service_json_sink(log_file):
        response = asyncio.run(http_exception_handler(request_for("/v1/teapots", "GET"), exc))
    assert response.status_code == 418
    assert json.loads(bytes(response.body))["code"] == MALFORMED_DETAIL_CODE
    (record,) = _warning_records(log_file)
    assert record["path"] == "/v1/teapots"
    assert record["method"] == "GET"
    assert record["status_code"] == 418
    assert record["detail_type"] == "str"


def test_warning_path_is_redacted_before_the_record_is_built(caplog):
    """RED (#2320): the extra is redacted at the call site, before any formatter sees it.

    caplog (no sink -- it would evict the capture handler) reads the raw extra; the
    sink's own string redaction would otherwise mask the call-site redaction mutant.
    """
    from crawlutron_rest.api.exceptions import http_exception_handler

    hostile = "/v1/jobs/https://user:pw@host/x"
    exc = HTTPException(status_code=418, detail="I'm a teapot")
    with caplog.at_level(logging.WARNING, logger="crawlutron_rest.api.exceptions"):
        asyncio.run(http_exception_handler(request_for(hostile, "GET"), exc))
    (record,) = [r for r in caplog.records if r.message == "non_envelope_http_exception"]
    assert record.path == "/v1/jobs/https://[REDACTED]@host/x"


def test_the_rendered_record_carries_no_credential(tmp_path):
    """The sink-rendered warning's path is redacted and the record carries no
    credential anywhere: the wire truth a deployment actually reads."""
    from crawlutron_rest.api.exceptions import http_exception_handler

    hostile = "/v1/jobs/https://user:pw@host/x"
    exc = HTTPException(status_code=418, detail="I'm a teapot")
    log_file = tmp_path / "service.jsonl"
    with service_json_sink(log_file):
        asyncio.run(http_exception_handler(request_for(hostile, "GET"), exc))
    (rendered,) = _warning_records(log_file)
    assert rendered["path"] == "/v1/jobs/https://[REDACTED]@host/x"
    assert "pw@" not in json.dumps(rendered)


def test_direct_funnel_warning_carries_no_request_fields(tmp_path):
    """QUIET (#2320): an out-of-request funnel caller (no handler context) keeps
    the bare record -- no path/method keys, the pre-#2320 shape."""
    from crawlutron_rest.api.exceptions import error_envelope_from_detail

    log_file = tmp_path / "service.jsonl"
    with service_json_sink(log_file):
        error_envelope_from_detail("Not Found", 404)
    (record,) = _warning_records(log_file)
    assert "path" not in record
    assert "method" not in record
    assert record["status_code"] == 404
    assert record["detail_type"] == "str"
