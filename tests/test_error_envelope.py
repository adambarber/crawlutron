"""The envelope contract: every HTTP error body is exactly {code, message, details}.
The pre-helper state had 13 literals across 7 files, three silently omitting
`details`; the factory is the single definition now, held there by the AST gate.
"""

import asyncio
import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from crawlutron.service.errors import QuotaRefusal
from crawlutron_rest.api.exceptions import error_envelope, http_error
from tests._host_assert import host_in_text
from tests._log_sink import records, service_json_sink


def _bare_request() -> Request:
    """The smallest scope a Starlette ``Request`` can be built from. The handler never
    reads its request, so tests once used a ``SimpleNamespace`` -- a stand-in for a
    type the handler is registered to receive; a real one keeps that shape on the path.
    """
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})


class TestErrorEnvelope:
    def test_shape_is_code_message_details(self):
        assert error_envelope("not_found", "nope") == {"code": "not_found", "message": "nope", "details": {}}

    def test_details_default_never_none(self):
        # The handler unwrap does `detail.get("details") or {}`, but the wire contract is details-is-present;
        # a None must not survive the factory.
        envelope = error_envelope("validation_error", "bad", None)
        assert envelope["details"] == {}

    def test_details_content_preserved(self):
        envelope = error_envelope("pending", "still running", {"status": "RUNNING"})
        assert envelope["details"] == {"status": "RUNNING"}

    def test_http_error_carries_envelope_detail(self):
        exc = http_error(422, "validation_error", "bad input", {"errors": [{"msg": "x"}]})
        assert isinstance(exc, HTTPException)
        assert exc.status_code == 422
        assert exc.detail == {
            "code": "validation_error",
            "message": "bad input",
            "details": {"errors": [{"msg": "x"}]},
        }

    def test_handler_unwraps_to_same_wire_shape(self):
        from crawlutron_rest.api.exceptions import http_exception_handler

        exc = http_error(503, "browser_pool_unavailable", "pool is down")
        response = asyncio.run(http_exception_handler(_bare_request(), exc))
        assert json.loads(bytes(response.body)) == {
            "code": "browser_pool_unavailable",
            "message": "pool is down",
            "details": {},
        }

    @pytest.mark.parametrize("status", [400, 404, 422, 503])
    def test_status_codes_pass_through(self, status):
        assert http_error(status, "c", "m").status_code == status

    def test_pool_down_factory_shares_canonical_message(self):
        from crawlutron_rest.api.exceptions import BROWSER_POOL_MESSAGE, browser_pool_unavailable

        default = browser_pool_unavailable()
        assert (default.status, default.code, default.message, default.details) == (
            503,
            "browser_pool_unavailable",
            BROWSER_POOL_MESSAGE,
            None,
        )
        override = browser_pool_unavailable("exhausted: 4/4")
        # Compared whole rather than indexed into a detail dict: the DomainError carrier
        # holds the triplet directly, and asserting the full shape is this file's own job.
        assert (override.status, override.code, override.message) == (
            503,
            "browser_pool_unavailable",
            "exhausted: 4/4",
        )


class TestEnvelopeFromDetail:
    """The funnel is the only way an HTTPException detail becomes a wire body."""

    def test_conforming_detail_unwraps_one_to_one(self):
        from crawlutron_rest.api.exceptions import error_envelope_from_detail

        exc = http_error(404, "not_found", "Unknown job_id: x")
        assert error_envelope_from_detail(exc.detail, 404) == exc.detail

    def test_non_conforming_detail_gets_the_declared_synthetic_code(self, caplog):
        """A string detail is logged loudly, not laundered into http_<status>."""
        import logging

        from crawlutron_rest.api.exceptions import MALFORMED_DETAIL_CODE, error_envelope_from_detail

        with caplog.at_level(logging.WARNING, logger="crawlutron_rest.api.exceptions"):
            body = error_envelope_from_detail("Not Found", 404)
        assert body == {
            "code": MALFORMED_DETAIL_CODE,
            "message": "Request failed",
            "details": {"status_code": 404},
        }
        assert any(r.message == "non_envelope_http_exception" for r in caplog.records), caplog.text
        assert not any(r.message.startswith("http_") for r in caplog.records)

    def test_none_detail_takes_the_same_path(self):
        from crawlutron_rest.api.exceptions import MALFORMED_DETAIL_CODE, error_envelope_from_detail

        body = error_envelope_from_detail(None, 500)
        assert body["code"] == MALFORMED_DETAIL_CODE
        assert body["details"] == {"status_code": 500}

    def test_handler_keeps_wire_status_for_non_conforming_detail(self):
        """The numeric status survives; only the fabricated code dies."""
        from crawlutron_rest.api.exceptions import MALFORMED_DETAIL_CODE, http_exception_handler

        exc = HTTPException(status_code=418, detail="I'm a teapot")
        response = asyncio.run(http_exception_handler(_bare_request(), exc))
        assert response.status_code == 418
        assert json.loads(bytes(response.body)) == {
            "code": MALFORMED_DETAIL_CODE,
            "message": "Request failed",
            "details": {"status_code": 418},
        }

    async def test_live_app_404_is_the_conforming_handler_path(self, async_client):
        """App-raised 404s unwrap 1:1 through the funnel (not the fallback): Starlette's
        route-miss 404 is the base class, outside the registered handler's MRO match, so
        the synthetic code only ever means a non-conforming construction.
        """
        resp = await async_client.get("/v1/jobs/definitely-not-a-job")
        assert resp.status_code == 404
        assert resp.json() == {
            "code": "not_found",
            "message": "Unknown job_id: definitely-not-a-job",
            "details": {},
        }

    async def test_unknown_route_404_reports_the_malformed_synthetic_code(self, async_client):
        """#668 wire-shape EVOLUTION: a route-miss surfaces as the not_found envelope metered through the
        anonymous bucket, with BOTH discovery links in details.
        """
        resp = await async_client.get("/v1/definitely-not-a-route")
        assert resp.status_code == 404
        body = resp.json()
        assert set(body) == {"code", "message", "details"}, body
        assert body["code"] == "not_found"
        assert body["details"] == {
            "capabilities": "/.well-known/crawler-service",
            "docs": "/docs",
        }

    async def test_method_not_allowed_405_is_the_envelope(self, async_client):
        """A 405 on a known route is also a framework-level starlette HTTPException and
        must surface as the envelope, not fastapi's {"detail": ...}."""
        resp = await async_client.post("/health")
        assert resp.status_code == 405
        body = resp.json()
        assert set(body) == {"code", "message", "details"}, body
        assert body["details"] == {"status_code": 405}

    async def test_unhandled_in_handler_exception_is_a_envelope_500(self):
        """A generic exception escaping a handler must yield the envelope, not Starlette's text/plain
        'Internal Server Error' -- ServerErrorMiddleware always re-raises after sending for logging. A
        throwaway app carries the REAL error surface so the shared route table is never mutated.
        """
        import httpx
        from fastapi import FastAPI

        from crawlutron_rest.main import install_error_surface

        app = FastAPI()
        install_error_surface(app)

        @app.get("/boom")
        async def _boom():
            raise RuntimeError("kaboom")

        async with httpx.ASGITransport(app=app, raise_app_exceptions=False) as transport:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/boom")

        assert resp.status_code == 500
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.json() == {
            "code": "internal_error",
            "message": "Unhandled exception in request handling",
            "details": {},
        }

    async def test_unhandled_exception_logs_one_structured_record(self, tmp_path):
        """The catch-all 500 renders one JSON sink record: the traceback survives,
        redacted by the sink, and never carries the request's secret fields."""
        import httpx
        from fastapi import FastAPI

        from crawlutron_rest.main import install_error_surface

        app = FastAPI()
        install_error_surface(app)

        @app.get("/boom")
        async def _boom():
            raise RuntimeError("failed GET https://example.com/x?token=s3cret")

        log_file = tmp_path / "service.jsonl"
        with service_json_sink(log_file):
            async with httpx.ASGITransport(app=app, raise_app_exceptions=False) as transport:
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    resp = await client.get(
                        "/boom?token=s3cret",
                        headers={"X-Secret": "s3cret"},
                    )

        assert resp.status_code == 500
        assert resp.json() == {
            "code": "internal_error",
            "message": "Unhandled exception in request handling",
            "details": {},
        }
        lines = records(log_file)
        records_for_door = [line for line in lines if line["message"] == "unhandled_request_error"]
        assert len(records_for_door) == 1, [line["message"] for line in lines]
        record = records_for_door[0]
        assert record["level"] == "ERROR"
        assert str(record["request_id"]).startswith("crawl_")
        assert record["path"] == "/boom"
        assert record["method"] == "GET"
        assert "s3cret" not in json.dumps(record)
        assert "exception" not in record, "#1995: no raw exc_info tuple reaches the record"
        assert "Traceback (most recent call last):" in str(record["traceback"])
        assert host_in_text(str(record["error_detail"]), "example.com")


class TestDetailRedactionAndFalsyPayloads:
    """#1962: a detail key redacts like a value, and a legal falsy payload survives."""

    @staticmethod
    def _rendered(details, message="refused"):
        from crawlutron.service.error_rendering import ErrorDoor, render_error
        from crawlutron.service.errors import DomainError

        return render_error(DomainError(400, "bad_request", message, details), ErrorDoor.REST)

    def test_a_detail_key_carrying_credentials_is_masked_like_a_value(self):
        # Measured before the fix: a credential in a key passed through while the same value masked.
        # Killer mutant: `{key: _wire_value(item)}` -- keys pass through untouched.
        rendered = self._rendered({"https://user:pw@host": 3, "also": "https://user:pw@host/x"})
        assert rendered.details == {
            "https://[REDACTED]@host": 3,
            "also": "https://[REDACTED]@host/x",
        }
        assert "pw@" not in json.dumps(rendered.envelope)

    @pytest.mark.parametrize("payload", [[], 0, "", False])
    def test_a_present_falsy_payload_is_never_rewritten_to_empty(self, payload):
        # Measured before the fix: each of these became `{}` through `details or {}`.
        # Killer mutant: `details or {}` in `error_envelope`; `type` pins `False` against `0`.
        details = error_envelope("bad", "m", payload)["details"]
        assert type(details) is type(payload), details
        assert details == payload
        rendered = self._rendered(payload)
        assert type(rendered.details) is type(payload), rendered.details
        assert rendered.details == payload

    def test_three_keys_that_mask_alike_all_survive(self):
        # A redacted key can collide more than once; each later entry takes the next free ordinal.
        # Killer mutant: a single fixed suffix (`f"{base}#2"`) instead of the ordinal loop.
        rendered = self._rendered(
            {
                "https://a.test/x?token=one": "first",
                "https://a.test/x?token=two": "second",
                "https://a.test/x?token=three": "third",
            }
        )
        assert rendered.details == {
            "https://a.test/x?token=[REDACTED]": "first",
            "https://a.test/x?token=[REDACTED]#2": "second",
            "https://a.test/x?token=[REDACTED]#3": "third",
        }

    def test_a_secret_free_payload_is_returned_byte_identical(self):
        # QUIET: redaction must not reshape a payload that carries no URL span.
        payload = {"status": "RUNNING", "pages": [1, 2], "ok": True}
        rendered = self._rendered(payload)
        assert json.dumps(rendered.details, sort_keys=True) == json.dumps(payload, sort_keys=True)

    def test_a_nested_detail_key_is_masked_and_a_nested_collision_survives(self):
        # ``validation_refusal`` emits details -> list -> dict, so the recursion must mask keys there.
        # Killer mutant: the list branch stops recursing (`[item for item in value]`).
        rendered = self._rendered(
            {"errors": [{"https://a.test/x?token=one": 1, "https://a.test/x?token=two": 2}]}
        )
        assert rendered.details == {
            "errors": [{"https://a.test/x?token=[REDACTED]": 1, "https://a.test/x?token=[REDACTED]#2": 2}]
        }

    def test_a_caller_key_spelling_the_marker_collapses_and_renumbers(self):
        # The display door normalizes a key spelling `[REDACTED]#2` back to the base, so the
        # caller cannot smuggle the `#2` slot; `if` for `while` then overwrites instead.
        rendered = self._rendered(
            {
                "https://a.test/x?token=[REDACTED]#2": "caller",
                "https://a.test/x?token=one": "first",
                "https://a.test/x?token=two": "second",
            }
        )
        assert rendered.details == {
            "https://a.test/x?token=[REDACTED]": "caller",
            "https://a.test/x?token=[REDACTED]#2": "first",
            "https://a.test/x?token=[REDACTED]#3": "second",
        }

    def test_a_caller_message_keeps_its_controls_and_masks_only_the_url(self):
        # #1995: the wire is caller-visible, so the display door owns it, not the log door.
        # Killer mutant: `redact_urls_in_text` inside `_wire_value`.
        rendered = self._rendered(None, "line one\nline two https://user:pw@host/x")
        assert rendered.message == "line one\nline two https://[REDACTED]@host/x"


class TestCrossDoorErrorParity:
    """One typed refusal renders the same triplet to every door."""

    @staticmethod
    def _refusal() -> QuotaRefusal:
        return QuotaRefusal("concurrency quota: 4/4 pages in flight")

    def _rendered(self):
        from crawlutron.service.error_rendering import ErrorDoor, render_error

        return {door: render_error(self._refusal(), door) for door in ErrorDoor}

    def test_code_and_details_match_across_all_four_doors(self):
        rendered = self._rendered()
        assert len(rendered) == 4
        assert {r.code for r in rendered.values()} == {"quota_exceeded"}
        assert len({json.dumps(r.details, sort_keys=True) for r in rendered.values()}) == 1

    def test_every_door_shares_one_status(self):
        assert {r.status for r in self._rendered().values()} == {429}

    def test_mcp_error_wire_publishes_no_structured_content(self):
        """The MCP door agrees with the tool-result invariant: an error shapes no data.

        Killer mutant: restoring ``structuredContent`` to the MCP wire in
        ``error_rendering``, the contradiction #2238 had to unpick twice.
        """
        wire = self._rendered()["mcp"].wire
        assert "structuredContent" not in wire, wire
        assert wire["isError"] is True, wire
        assert wire["content"] == [{"type": "text", "text": wire["content"][0]["text"]}], wire

    def test_cli_and_sdk_wires_are_the_shared_envelope(self):
        rendered = self._rendered()
        assert rendered["cli"].wire == rendered["rest"].wire
        assert rendered["sdk"].wire == rendered["rest"].wire

    def test_rest_handler_emits_the_rendered_wire(self):
        from crawlutron_rest.api.exceptions import domain_error_handler

        rendered = self._rendered()["rest"]
        response = asyncio.run(domain_error_handler(_bare_request(), self._refusal()))
        assert response.status_code == rendered.status
        assert json.loads(bytes(response.body)) == rendered.wire

    def test_mcp_tool_result_keeps_the_shared_envelope_off_the_wire(self):
        from crawlutron_mcp.handlers import tool_result

        async def _raise():
            raise self._refusal()

        result = asyncio.run(tool_result(_raise()))
        rendered = self._rendered()["mcp"]
        assert result.is_error is True
        assert result.structured == rendered.envelope
        assert result.wire_structured() is None

    def test_sdk_consumes_the_rendered_envelope_into_a_typed_error(self):
        from crawlutron_sdk.errors import error_from_response

        rendered = self._rendered()["sdk"]
        error = error_from_response(rendered.status, dict(rendered.wire))
        assert error.code == "quota_exceeded"
        assert error.status_code == 429
