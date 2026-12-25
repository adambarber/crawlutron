"""Public-door closure rows for wrapped/split-name tokens across CLI, MCP, watch and extraction."""

from __future__ import annotations

import pytest

from crawlutron.service.error_rendering import ErrorDoor, render_error
from crawlutron.service.errors import DomainError
from crawlutron_extract import extract
from crawlutron_extract.url_carrier import project_reference
from crawlutron_mcp.tool_results import bounded_echo
from crawlutron_mcp.transport import ServiceRefusal
from safe_url import HostPolicy
from safe_url.text_delimiters import DELIMITERS
from safe_url.url_redaction import mask_urls_for_display, redact_urls_in_text
from tests._redaction_helpers import watch_for

_CANARY = "S3CR3TXYZ"
_POLICY = HostPolicy.unrestricted()


def _wrapper_tokens() -> tuple[tuple[str, str], ...]:
    return tuple(
        item
        for wrapper in DELIMITERS
        for item in (
            (f"{wrapper.opener}https://token:S3CR3TXYZ/x{wrapper.closer}", "[REDACTED]"),
            (f"{wrapper.opener}https://host:badport/x{wrapper.closer}:", "[REDACTED]:"),
            (f"{wrapper.opener}https://host:badport/x{wrapper.closer}.", "[REDACTED]."),
        )
    )


@pytest.mark.parametrize(("token", "expected"), _wrapper_tokens())
def test_cli_doors_mask_every_wrapper_token_exact(token: str, expected: str, capsys) -> None:
    """CLI redacted_line/usage/argv doors mask all 19 wrappers with exact suffix bytes."""
    from crawlutron_cli.__main__ import EXIT_USAGE, main
    from crawlutron_cli.dispatch import usage_error
    from crawlutron_cli.output import redacted_line

    assert redacted_line(token) == expected.encode(), token
    assert usage_error(token) == (
        f"crawlutron: unknown command '{expected}'; valid commands: crawl, admit, up, service, mcp, audit"
    ), token
    assert main([token]) == EXIT_USAGE
    assert capsys.readouterr().err.strip() == usage_error(token)


@pytest.mark.parametrize(("token", "expected"), _wrapper_tokens())
def test_webhook_admission_and_mcp_masks_every_wrapper_token_exact(token: str, expected: str) -> None:
    """Webhook admission, MCP refusal and bounded echo never echo wrapper canaries."""
    from crawlutron.models.webhook_target import WebhookTarget

    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(token, host_policy=_POLICY)
    assert str(caught.value) == "unsupported_scheme", token
    assert _CANARY not in str(caught.value)
    refusal = ServiceRefusal(token, token, message=token, data={"hint": token}, retry_after=token)
    assert refusal.detail == expected
    assert refusal.message == expected
    assert refusal.retry_after == expected
    assert refusal.data == {"hint": expected}
    assert refusal.base_url == "<unparseable-url>"
    assert _CANARY not in str(refusal)
    assert bounded_echo(token) == "[REDACTED]"


@pytest.mark.parametrize("row", DELIMITERS, ids=[row.kind.value for row in DELIMITERS])
def test_watch_and_extraction_mask_every_wrapper_and_split_name_shape(row) -> None:
    """Watch dumps and extraction metadata/frames/trees mask every wrapper shape exactly."""
    from crawlutron.extraction.trees import html_diagnostics
    from safe_url import NormalizedUrl

    wrapped = f"{row.opener}https://token:S3CR3TXYZ/x{row.closer}"
    watch = watch_for(wrapped)
    assert watch.model_dump()["url"] == "<unparseable-url>", wrapped
    assert watch.redacted_url() == "<unparseable-url>", wrapped
    quote = "'" if '"' in wrapped else '"'
    html = f'<meta property="og:url" content={quote}{wrapped}{quote}>'.encode()
    metadata = extract(html, "text/html", url="https://e.test/page").metadata
    assert metadata["og_url"] == "<unparseable-url>", wrapped
    frame_html = f"<iframe src={quote}{wrapped}{quote}></iframe>".encode()
    assert extract(frame_html, "text/html").frames[0]["src"] == "[REDACTED]", wrapped
    diagnostics = html_diagnostics(frame_html.decode(), NormalizedUrl("https://e.test/", policy=_POLICY))
    assert diagnostics["frames"][0]["url"] == "https://e.test/[REDACTED]", wrapped
    assert _CANARY not in str(watch.model_dump()) and _CANARY not in str(diagnostics)

    split = f"{row.opener}token:S3CR3TXYZ"
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(split, keep_fragment=True) == "[REDACTED]", split
    assert project_reference(split, keep_fragment=True).text == "[REDACTED]", split


def test_service_mcp_and_extraction_split_name_rows_exact() -> None:
    """Split-name and JSON rows mask exactly in service render, MCP and extraction doors."""
    for token in (
        "pa(ssword=S3CR3TXYZ",
        "to(ken:S3CR3TXYZ",
        "to)ken:S3CR3TXYZ",
        '{"pa(ssword":"S3CR3TXYZ"}',
    ):
        refusal = ServiceRefusal(token, token, message=token, data={"hint": token}, retry_after=token)
        for field in (refusal.detail, refusal.message, refusal.retry_after):
            assert field == "[REDACTED]"
        assert refusal.data == {"hint": "[REDACTED]"}
        assert refusal.base_url == "<unparseable-url>"
        assert _CANARY not in str(refusal)
        assert bounded_echo(token) == "[REDACTED]"
        error = render_error(DomainError(400, "bad_request", token), ErrorDoor.MCP)
        assert error.message == "[REDACTED]"
        assert _CANARY not in str(error)
        html = f'<meta property="og:url" content="{token}">'.encode()
        metadata = extract(html, "text/html", url="https://e.test/page").metadata
        assert metadata["og_url"] == "[REDACTED]"
        assert _CANARY not in metadata["og_url"]
        frame_html = f'<iframe src="{token}"></iframe>'.encode()
        assert extract(frame_html, "text/html").frames[0]["src"] == "[REDACTED]"
        assert _CANARY not in str(extract(frame_html, "text/html").frames[0])
