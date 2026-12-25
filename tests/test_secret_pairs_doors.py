"""Door inheritance matrix for the shared pair grammar closure (#2455, #2386, #2435)."""

from __future__ import annotations

import pytest

from crawlutron_extract import extract
from crawlutron_extract.url_carrier import project_reference
from safe_url import HostPolicy, NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._redaction_helpers import watch_for

_CANARY = "SECRETVAL"
_POLICY = HostPolicy.unrestricted()
_SOURCE = NormalizedUrl("https://example.test/", policy=_POLICY)

_HOSTILE_URLS = (
    "https://e.test/p?q=token:SECRETVAL",
    "https://e.test/p?q=token%3ASECRETVAL",
    "https://e.test/p?q=token%253ASECRETVAL",
    "https://e.test/p?q=token&colon;SECRETVAL",
    "https://e.test/p?token:SECRETVAL=1",
    "https://e.test/p?q=%22token%22:SECRETVAL",
    "https://e.test/p?q=(token):SECRETVAL",
    "https://e.test/token:SECRETVAL",
    "https://e.test/token%3ASECRETVAL",
    "https://e.test/p;q=token:SECRETVAL",
    "https://e.test/p;token",
    "https://e.test/p&token",
    "https://e.test/p;password",
    "https://e.test/p#q=token:SECRETVAL",
    "https://token%3ASECRETVAL@host.example/x",
    "https://u:p@host.example/x",
)

_WRAP_ROWS = (
    ("https://e.test/p?q=(token:SECRETVAL]", "https://e.test/p?[REDACTED]", "query parameter"),
    ("https://e.test/p?q=(token:SECRETVAL", "https://e.test/p?[REDACTED]", "query parameter"),
    ("https://e.test/p?q=[token:SECRETVAL)", "https://e.test/p?[REDACTED]", "query parameter"),
    ('https://e.test/p?q="(token:SECRETVAL)"', "https://e.test/p?[REDACTED]", "query parameter"),
    ("https://e.test/p?q=%28token%3ASECRETVAL", "https://e.test/p?[REDACTED]", "query parameter"),
    ("https://e.test/(token:SECRETVAL", "https://e.test/[REDACTED]", "path"),
    ("https://e.test/p#(token:SECRETVAL", "https://e.test/p#[REDACTED]", "fragment"),
    ("https://token(/x", "https://[REDACTED]/x", "authority"),
    ("https://host<token/x", "https://[REDACTED]/x", "authority"),
    ("https://e.test/p?q=token:", "https://e.test/p?[REDACTED]", "query parameter"),
    ("https://e.test/p?q=token:;", "https://e.test/p?[REDACTED]", "query parameter"),
)
_WRAP_URLS = tuple(row[0] for row in _WRAP_ROWS)
_WRAP_TOKENS = (
    "(token:SECRETVAL]",
    "(token:SECRETVAL",
    "[token:SECRETVAL)",
    "{token:SECRETVAL)",
    "<token:SECRETVAL)",
    '"(token:SECRETVAL)"',
    "%28token%3ASECRETVAL",
    "token:SECRETVAL)",
)

_HOSTILE_TOKENS = (
    *_HOSTILE_URLS,
    *_WRAP_URLS,
    "token:SECRETVAL",
    '"token":SECRETVAL',
    "(token):SECRETVAL",
    "?q=token:SECRETVAL",
    *_WRAP_TOKENS,
)


def test_cli_doors_mask_nested_colon_pairs_with_exact_bytes(capsys) -> None:
    """Kills mutant: CLI dispatch/usage/echo doors bypassing the shared pair chokepoint."""
    from crawlutron_cli.__main__ import EXIT_USAGE, main
    from crawlutron_cli.dispatch import crawl_url, usage_error
    from crawlutron_cli.output import redacted_line

    for token in _HOSTILE_TOKENS:
        assert redacted_line(token) == b"[REDACTED]", token
        assert usage_error(token) == (
            "crawlutron: unknown command '[REDACTED]'; valid commands: crawl, admit, up, service, mcp, audit"
        ), token
    for url in (
        "https://e.test:bad/p?q=token:SECRETVAL",
        "https://e.test:bad/token:SECRETVAL",
        "https://e.test:bad/p;q=token:SECRETVAL",
        "https://e.test:bad/p#q=token:SECRETVAL",
    ):
        with pytest.raises(ValueError) as caught:
            crawl_url(url)
        assert str(caught.value) == "not a crawl URL: '[REDACTED]'; its port is not a number", url
    for token in _WRAP_TOKENS:
        assert main([token]) == EXIT_USAGE
        assert capsys.readouterr().err.strip() == usage_error(token)
    assert main(["token:SECRETVAL"]) == EXIT_USAGE
    assert capsys.readouterr().err.strip() == (
        "crawlutron: unknown command '[REDACTED]'; valid commands: crawl, admit, up, service, mcp, audit"
    )


@pytest.mark.parametrize(
    ("url", "location", "shown"),
    [
        ("https://receiver.example/hook?q=token:SECRETVAL", "query parameter", "[REDACTED]"),
        ("https://receiver.example/hook?token:SECRETVAL", "query parameter", "token"),
        ("https://receiver.example/hook?q=token%3ASECRETVAL", "query parameter", "[REDACTED]"),
        ("https://receiver.example/hook/token:SECRETVAL", "path", "[REDACTED]"),
        ("https://receiver.example/hook/p;q=token:SECRETVAL", "path", "[REDACTED]"),
        ("https://receiver.example/hook/p;token", "path", "[REDACTED]"),
        ("https://receiver.example/hook#q=token:SECRETVAL", "fragment", "[REDACTED]"),
        ("https://receiver.example/hook#token:SECRETVAL", "fragment", "token"),
        *((url, location, "[REDACTED]") for url, _expected, location in _WRAP_ROWS),
    ],
)
def test_webhook_admission_refuses_nested_colon_pairs_with_exact_message(
    url: str, location: str, shown: str
) -> None:
    """Kills mutant: WebhookTarget.admit using a second scanner or echoing nested values."""
    from crawlutron.models.webhook_target import WebhookTarget

    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(url, host_policy=_POLICY)
    assert str(caught.value) == (
        f"webhook URL {location} {shown!r} carries credential-shaped vocabulary"
        " and is refused; webhook auth is policy credentials, never URL params"
    ), url
    assert _CANARY not in str(caught.value)


def test_webhook_admission_refuses_raw_and_encoded_userinfo_with_base_literal() -> None:
    """Kills mutant: authority userinfo colon pair escaping the shared authority fence."""
    from crawlutron.models.webhook_target import WebhookTarget

    for raw in ("https://u:p@receiver.example/hook", "https://token%3ASECRETVAL@receiver.example/hook"):
        with pytest.raises(ValueError) as caught:
            WebhookTarget.admit(raw, host_policy=_POLICY)
        assert str(caught.value) == "userinfo_refused", raw


_ROW_QUERY = ("https://e.test/p?q=token:SECRETVAL", "https://e.test/p?[REDACTED]")
_ROW_PATH = ("https://e.test/token:SECRETVAL", "https://e.test/[REDACTED]")
_ROW_PATH_MATRIX = ("https://e.test/p;q=token:SECRETVAL", "https://e.test/[REDACTED]")
_ROW_FRAGMENT = ("https://e.test/p#token:SECRETVAL", "https://e.test/p#[REDACTED]")
_ROW_FRAGMENT_Q = ("https://e.test/p#q=token:SECRETVAL", "https://e.test/p#[REDACTED]")
_ROW_FRAGMENT_DROPPED = ("https://e.test/p#q=token:SECRETVAL", "https://e.test/p")
_ROW_USERINFO = ("https://token%3ASECRETVAL@host.example/x", "https://[REDACTED]@host.example/x")


@pytest.mark.parametrize(
    ("url", "expected"),
    (
        _ROW_QUERY,
        _ROW_PATH,
        _ROW_PATH_MATRIX,
        _ROW_FRAGMENT,
        _ROW_FRAGMENT_Q,
        *((url, expected) for url, expected, _location in _WRAP_ROWS),
    ),
)
def test_watch_state_dump_and_repr_never_echo_nested_colon_values(url: str, expected: str) -> None:
    """Kills mutant: WatchState serializer or repr bypassing the shared pair grammar."""
    watch = watch_for(url)
    dumped = watch.model_dump()
    assert dumped["url"] == expected, url
    assert watch.redacted_url() == expected, url
    assert _CANARY not in watch.model_dump_json()
    assert _CANARY not in repr(watch)


@pytest.mark.parametrize(
    ("url", "expected"),
    (
        _ROW_QUERY,
        _ROW_PATH,
        _ROW_FRAGMENT_DROPPED,
        _ROW_USERINFO,
        *((url, expected.split("#")[0]) for url, expected, _location in _WRAP_ROWS),
    ),
)
def test_mcp_shown_transport_and_tool_results_mask_nested_colon_pairs(url: str, expected: str) -> None:
    """Kills mutant: MCP ServiceRefusal/bounded_echo/error rendering bypassing the chokepoint."""
    from crawlutron.service.error_rendering import ErrorDoor, render_error
    from crawlutron.service.errors import DomainError
    from crawlutron_mcp.tool_results import bounded_echo
    from crawlutron_mcp.transport import ServiceRefusal

    refusal = ServiceRefusal(url, url, message=url, data={"hint": url}, retry_after=url)
    assert refusal.base_url == expected, url
    assert refusal.detail == "[REDACTED]"
    assert refusal.message == "[REDACTED]"
    assert refusal.retry_after == "[REDACTED]"
    assert refusal.data == {"hint": "[REDACTED]"}
    assert expected in str(refusal)
    assert _CANARY not in str(refusal)
    assert bounded_echo(url) == "[REDACTED]"
    error = render_error(DomainError(400, "bad_request", url), ErrorDoor.MCP)
    assert error.message == "[REDACTED]"


@pytest.mark.parametrize(
    ("url", "expected"),
    (
        _ROW_QUERY,
        _ROW_PATH,
        _ROW_PATH_MATRIX,
        _ROW_FRAGMENT,
        *((url, expected) for url, expected, _location in _WRAP_ROWS),
    ),
)
def test_extraction_project_reference_frames_and_trees_mask_nested_colon_pairs(
    url: str, expected: str
) -> None:
    """Kills mutant: extraction carriers or trees diagnostics bypassing the shared grammar."""
    from crawlutron.extraction.trees import html_diagnostics

    assert project_reference(url, keep_fragment=True).text == expected, url
    quote = "'" if '"' in url else '"'
    metadata_html = f'<meta property="og:url" content={quote}{url}{quote}>'.encode()
    metadata = extract(metadata_html, "text/html", url="https://e.test/page").metadata
    assert metadata["og_url"] == expected, url
    assert _CANARY not in metadata["og_url"]
    html = f"<iframe src={quote}{url}{quote}></iframe>".encode()
    assert extract(html, "text/html").frames[0]["src"] == expected, url
    diagnostics = html_diagnostics(html.decode(), _SOURCE)
    frame = diagnostics["frames"][0]
    assert frame["url"] == expected, url
    assert _CANARY not in str(frame)


@pytest.mark.parametrize("door", [redact_urls_in_text, mask_urls_for_display])
def test_text_doors_mask_nested_colon_tokens_both_sinks(door) -> None:
    """Kills mutant: one text door still using the old '='-only scanner."""
    for token in _HOSTILE_TOKENS:
        shown = door(token, keep_fragment=True)
        assert shown == "[REDACTED]", (token, shown)
    quiet = "https://e.test/p?q=hello"
    assert door(quiet, keep_fragment=True) == quiet
    assert redact_url("https://e.test/p?q=hello", keep_fragment=True, sink=NameSink.CALLER_VISIBLE) == quiet


@pytest.mark.parametrize(
    ("url", "expected"), tuple((url, expected) for url, expected, _location in _WRAP_ROWS)
)
def test_admission_refuses_failclosed_wrappers_without_echoing_canary(url: str, expected: str) -> None:
    """Kills mutant: admission finding bypassing unresolved fail-closed wrapper candidates."""
    from safe_url.url_admission import (
        FindingRefusal,
        LiteralRefusal,
        admission_refusal_message,
        admit_checked_url,
    )

    outcome = admit_checked_url(url, policy=_POLICY)
    assert isinstance(outcome, (FindingRefusal, LiteralRefusal)), url
    if isinstance(outcome, FindingRefusal):
        message = admission_refusal_message("webhook URL", outcome.finding)
        assert _CANARY not in message
        assert "'[REDACTED]'" in message, message
