"""MCP error surfaces carry the redaction chokepoint, never a reflected credential (#1392).

Split out of ``tests/test_url_log_redaction.py`` along the seam between URL log
redaction and the MCP door: this module owns the server's own error fields.
"""

from __future__ import annotations

import logging


class TestMcpErrorFieldsNeverReflectCredentials:
    """MCP error text and structured fields carry the redaction chokepoint."""

    ATTACK = "https://user:s3cret@evil.example/hook?token=leak"

    @staticmethod
    def _body():
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
                "name": "crawl",
                "arguments": {},
            },
        }

    @staticmethod
    def _call(body, *, protocol="2026-07-28", method="tools/call", name="crawl"):
        import asyncio

        from crawlutron_mcp.server import handle_mcp_request

        return asyncio.run(
            handle_mcp_request(
                body,
                protocol_version_header=protocol,
                method_header=method,
                name_header=name,
                settings=None,
                shutdown_event=None,
            )
        )

    @staticmethod
    def _assert_no_leak(payload):
        text = str(payload)
        assert "s3cret" not in text and "leak" not in text

    def test_name_header_mismatch_never_reflects_the_header(self):
        _status, payload = self._call(self._body(), name=self.ATTACK)
        self._assert_no_leak(payload)
        assert payload["error"]["data"]["code"] == "header_mismatch"

    def test_name_header_credential_never_reaches_a_log(self, caplog):
        """The Mcp-Name header is compared, never logged; its credential stays out of every sink (#1392)."""
        with caplog.at_level(logging.DEBUG, logger="crawlutron_mcp.server"):
            status, payload = self._call(self._body(), name=self.ATTACK)
        assert status == 400
        assert payload["error"]["data"]["code"] == "header_mismatch"
        seen = " ".join(str(v) for record in caplog.records for v in vars(record).values())
        seen += " " + " ".join(logging.Formatter().format(record) for record in caplog.records)
        assert "s3cret" not in seen and "leak" not in seen

    def test_method_header_mismatch_never_reflects_the_header(self):
        _status, payload = self._call(self._body(), method=self.ATTACK)
        self._assert_no_leak(payload)
        assert payload["error"]["data"]["code"] == "header_mismatch"

    def test_unknown_tool_name_never_reflects_the_name(self):
        body = self._body()
        body["params"]["name"] = self.ATTACK
        _status, payload = self._call(body, name=self.ATTACK)
        self._assert_no_leak(payload)
        assert payload["error"]["data"]["code"] == "unknown_tool"

    def test_unknown_method_never_reflects_the_method(self):
        body = self._body()
        body["method"] = self.ATTACK
        _status, payload = self._call(body, method=self.ATTACK)
        self._assert_no_leak(payload)
        assert payload["error"]["data"]["code"] == "unknown_method"

    def test_tool_error_message_and_structured_fields_are_redacted(self):
        import asyncio
        import json

        from crawlutron.service.errors import QuotaRefusal
        from crawlutron_mcp.tool_results import tool_result

        async def _raise():
            raise QuotaRefusal(f"quota exceeded at {self.ATTACK}")

        result = asyncio.run(tool_result(_raise()))
        wire = json.dumps(result.structured)
        assert "s3cret" not in wire and "leak" not in wire
        assert "[REDACTED]" in wire

    def test_a_validation_message_keeps_the_callers_controls(self):
        # #1995: a tool-error message is caller-visible, so the display door owns it.
        # Killer mutant: `redact_urls_in_text`, which rewrites the newline as an escape.
        from crawlutron_mcp.tool_results import validation_message

        assert (
            validation_message(ValueError("bad\nhttps://user:pw@host/x")) == "bad\nhttps://[REDACTED]@host/x"
        )

    def test_an_echoed_header_keeps_the_callers_controls(self):
        # The echoed protocol version is caller-visible wire text, so the display door owns it.
        # Killer mutant: `redact_urls_in_text`, which turns the newline into a literal escape.
        status, payload = self._call(self._body(), protocol="a\nb")
        assert status == 400
        assert payload["error"]["data"]["requested"] == "a\nb"

    def test_a_detail_key_is_redacted_as_a_key(self):
        # The walk redacts keys and values alike: a credential in a KEY must not pass through.
        # Killer mutant: masking values only, leaving `details` keys untouched (#1962).
        from crawlutron.service.error_rendering import ErrorDoor, render_error
        from crawlutron.service.errors import DomainError

        rendered = render_error(DomainError(400, "bad_request", "refused", {self.ATTACK: 3}), ErrorDoor.MCP)
        assert "s3cret" not in repr(rendered.details) and "leak" not in repr(rendered.details)
        assert "[REDACTED]" in repr(rendered.details)

    def test_caller_visible_error_payloads_keep_code_and_zipcode_exactly(self):
        from crawlutron.service.error_rendering import ErrorDoor, render_error
        from crawlutron.service.errors import DomainError

        url = "https://e.test/x?code=CANARY&zipcode=90210&token=SECRET"
        rendered = render_error(DomainError(400, "bad_request", url, {"url": url}), ErrorDoor.MCP)
        assert rendered.message == "https://e.test/x?code=CANARY&zipcode=90210&token=[REDACTED]"
        assert rendered.details == {"url": "https://e.test/x?code=CANARY&zipcode=90210&token=[REDACTED]"}

    def test_tool_result_helpers_keep_code_and_zipcode_and_strip_userinfo(self):
        from crawlutron_mcp.tool_results import bounded_echo, validation_message

        assert validation_message(ValueError("bad user:secret@host?code=CANARY&zipcode=90210")) == (
            "bad [REDACTED]@host?code=CANARY&zipcode=90210"
        )
        assert bounded_echo("a?code=1") == "a?code=1"

    def test_value_error_is_redacted_and_coded_not_raw_text(self):
        import asyncio
        import json

        from crawlutron_mcp.tool_results import tool_result

        async def _raise():
            raise ValueError("invalid target https://example.com/x?token=s3cret")

        result = asyncio.run(tool_result(_raise()))
        assert result.is_error is True
        assert "s3cret" not in result.text
        assert "[REDACTED]" in result.text
        wire = json.dumps(result.structured)
        assert '"code": "validation_error"' in wire
