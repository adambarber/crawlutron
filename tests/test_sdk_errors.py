"""Typed error hierarchy: status-to-class mapping and envelope preservation."""

from __future__ import annotations

import crawlutron_sdk
from crawlutron_sdk.errors import error_from_response


def test_package_root_exports_every_refusal_class():
    """Every service refusal class a caller can catch imports from the root."""
    module_errors = {name for name in crawlutron_sdk.errors.__all__ if name.endswith("Error")}
    root_errors = {name for name in crawlutron_sdk.__all__ if name.endswith("Error")}
    assert module_errors == root_errors, f"root is missing: {sorted(module_errors - root_errors)}"


def test_every_root_export_is_importable_from_the_root():
    """The root's ``__all__`` is derived from its submodules; every name resolves."""
    for name in crawlutron_sdk.__all__:
        assert getattr(crawlutron_sdk, name) is not None, name


def test_new_refusal_class_code_constants_match_their_wire_codes():
    """error_from_response overrides code from the envelope, so a drifting class
    constant is invisible to the mapping tests; pin the three newest."""
    assert crawlutron_sdk.CrawlutronBadRequestError.code == "bad_request"
    assert crawlutron_sdk.CrawlutronConflictError.code == "invalid_state"
    assert crawlutron_sdk.CrawlutronClientClosedRequestError.code == "client_disconnected"


def test_error_attributes():
    error = crawlutron_sdk.CrawlutronNotFoundError("gone", details={"request_id": "x"}, status_code=404)
    assert error.message == "gone"
    assert error.code == "not_found"
    assert error.details == {"request_id": "x"}
    assert error.status_code == 404
    assert str(error) == "gone"


def test_subclass_status_codes():
    assert crawlutron_sdk.CrawlutronBadRequestError.status_code == 400
    assert crawlutron_sdk.CrawlutronConflictError.status_code == 409
    assert crawlutron_sdk.CrawlutronClientClosedRequestError.status_code == 499
    assert crawlutron_sdk.CrawlutronUnauthorizedError.status_code == 401
    assert crawlutron_sdk.CrawlutronForbiddenError.status_code == 403
    assert crawlutron_sdk.CrawlutronRequestTooLargeError.status_code == 413
    assert crawlutron_sdk.CrawlutronTooManyRequestsError.status_code == 429
    assert crawlutron_sdk.CrawlutronNotFoundError.status_code == 404
    assert crawlutron_sdk.CrawlutronUnprocessableEntityError.status_code == 422
    assert crawlutron_sdk.CrawlutronAcceptedError.status_code == 202
    assert crawlutron_sdk.CrawlutronBadGatewayError.status_code == 502
    assert crawlutron_sdk.CrawlutronInsufficientStorageError.status_code == 507
    assert crawlutron_sdk.CrawlutronServiceUnavailableError.status_code == 503
    assert crawlutron_sdk.CrawlutronInternalServerError.status_code == 500
    assert crawlutron_sdk.CrawlutronTransportError.status_code is None


def test_error_family_catches():
    assert issubclass(crawlutron_sdk.CrawlutronNotFoundError, crawlutron_sdk.CrawlutronClientError)
    assert issubclass(crawlutron_sdk.CrawlutronClientError, crawlutron_sdk.CrawlutronError)
    assert issubclass(crawlutron_sdk.CrawlutronServiceUnavailableError, crawlutron_sdk.CrawlutronServerError)
    assert issubclass(crawlutron_sdk.CrawlutronServerError, crawlutron_sdk.CrawlutronError)


def test_error_from_response_maps_4xx():
    cases = {
        400: crawlutron_sdk.CrawlutronBadRequestError,
        409: crawlutron_sdk.CrawlutronConflictError,
        499: crawlutron_sdk.CrawlutronClientClosedRequestError,
        401: crawlutron_sdk.CrawlutronUnauthorizedError,
        403: crawlutron_sdk.CrawlutronForbiddenError,
        413: crawlutron_sdk.CrawlutronRequestTooLargeError,
        429: crawlutron_sdk.CrawlutronTooManyRequestsError,
        404: crawlutron_sdk.CrawlutronNotFoundError,
        422: crawlutron_sdk.CrawlutronUnprocessableEntityError,
        202: crawlutron_sdk.CrawlutronAcceptedError,
    }
    for status, klass in cases.items():
        error = error_from_response(status, {"code": "c", "message": "m", "details": {}})
        assert isinstance(error, klass), (status, type(error))
        assert error.status_code == status
        assert error.code == "c"
        assert error.message == "m"


def test_error_from_response_maps_5xx():
    cases = {
        500: crawlutron_sdk.CrawlutronInternalServerError,
        502: crawlutron_sdk.CrawlutronBadGatewayError,
        503: crawlutron_sdk.CrawlutronServiceUnavailableError,
    }
    for status, klass in cases.items():
        error = error_from_response(status, {"code": "c", "message": "m"})
        assert isinstance(error, klass)
        assert error.status_code == status


def test_error_from_response_unknown_status_is_base_error():
    error = error_from_response(418, {"code": "teapot", "message": "m"})
    assert isinstance(error, crawlutron_sdk.CrawlutronError)
    assert not isinstance(error, crawlutron_sdk.CrawlutronClientError)
    assert error.status_code == 418


def test_error_from_response_normalizes_details():
    error = error_from_response(400, {"code": "c", "message": "m", "details": "not-a-dict"})
    assert error.details == {}


def test_accepted_error_is_client_error():
    assert issubclass(crawlutron_sdk.CrawlutronAcceptedError, crawlutron_sdk.CrawlutronClientError)
    error = crawlutron_sdk.CrawlutronAcceptedError("accepted", status_code=202)
    assert error.status_code == 202


def test_transport_error_has_no_status():
    error = crawlutron_sdk.CrawlutronTransportError("network down")
    assert error.status_code is None
    assert error.code == "transport_error"


import httpx
import pytest

from crawlutron_sdk import CrawlutronClientSync
from crawlutron_sdk.errors import (
    CrawlutronInternalServerError,
    CrawlutronNotFoundError,
    CrawlutronTooManyRequestsError,
)
from crawlutron_sdk.models import AdmitRequest


def _sync_client(handler) -> CrawlutronClientSync:
    return CrawlutronClientSync(transport=httpx.MockTransport(handler), base_url="http://test")


def test_malformed_error_body_keeps_the_http_status():
    """An HTML error body still raises the typed error for its status."""
    with _sync_client(lambda request: httpx.Response(500, text="<html>boom</html>")) as client:
        with pytest.raises(CrawlutronInternalServerError) as caught:
            client.admit(AdmitRequest(url="https://example.com/"))
    assert caught.value.status_code == 500


def test_retry_wait_is_clamped(monkeypatch: pytest.MonkeyPatch):
    """A read's 429 Retry-After clamps to 30 seconds without a wall-clock sleep."""
    waits: list[float] = []

    def capture(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr("time.sleep", capture)
    with _sync_client(lambda request: httpx.Response(429, headers={"Retry-After": "9999"})) as client:
        with pytest.raises(CrawlutronTooManyRequestsError):
            client.capabilities()
    assert waits == [30.0, 30.0, 30.0]


def test_path_ids_are_percent_encoded():
    """Reserved delimiters in an id cannot redefine the request path."""
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(str(request.url))
        return httpx.Response(404, json={"code": "not_found", "message": "gone", "details": {}})

    with _sync_client(handler) as client:
        with pytest.raises(CrawlutronNotFoundError):
            client.get_job("a/b?c#d")
    assert paths == ["http://test/v1/jobs/a%2Fb%3Fc%23d"]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("nan", 2.0),
        ("inf", 2.0),
        ("-inf", 2.0),  # non-finite -> default 2
        ("-1", 0.0),  # negative -> clamped to floor 0
        ("100", 30.0),  # over-cap -> clamped to ceiling 30
        ("5", 5.0),
        ("30", 30.0),
        ("0", 0.0),  # in-range unchanged
    ],
)
def test_retry_wait_requires_finite_and_clamps_to_bounds(header, expected, monkeypatch):
    """Non-finite Retry-After defaults to 2; finite values clamp to [0, 30], no wall sleep."""
    captured: list[float] = []
    monkeypatch.setattr("time.sleep", lambda s: captured.append(s))
    with _sync_client(lambda request: httpx.Response(429, headers={"Retry-After": header})) as client:
        with pytest.raises(CrawlutronTooManyRequestsError):
            client.capabilities()
    assert captured == [expected] * 3


def test_insufficient_storage_is_its_own_507_class_not_an_internal_error():
    """A 507 retention refusal is a typed storage error, not a 500 alias."""
    error = error_from_response(507, {"code": "result_too_large", "message": "x"})
    assert type(error) is crawlutron_sdk.CrawlutronInsufficientStorageError
    assert isinstance(error, crawlutron_sdk.CrawlutronServerError)
    assert not isinstance(error, crawlutron_sdk.CrawlutronInternalServerError)
    assert error.status_code == 507
    assert error.code == "result_too_large"
    assert crawlutron_sdk.CrawlutronInsufficientStorageError.code == "result_store_refused"
