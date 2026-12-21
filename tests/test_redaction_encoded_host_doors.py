"""Encoded/host-label door matrix: P1-A quiet hosts and P1-C encoded/separator leaks."""

from __future__ import annotations

import pytest

from crawlutron.console import redacted_text
from crawlutron.models.policy_manifest import PolicyDecision, PolicyRule
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service.error_rendering import ErrorDoor, render_error
from crawlutron.service.errors import DomainError
from crawlutron_cli.dispatch import usage_error
from crawlutron_extract import extract
from crawlutron_mcp.transport import ServiceRefusal
from safe_url.host_policy import HostPolicy
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._redaction_helpers import watch_for

_POLICY = HostPolicy.unrestricted()


def _assert_masked_doors(case: str, expected_url: str) -> None:
    assert redacted_text(case) == "[REDACTED]"
    assert redacted_text(case, sink=NameSink.CALLER_VISIBLE) == "[REDACTED]"
    assert usage_error(case) == (
        "crawlutron: unknown command '[REDACTED]'; valid commands: crawl, admit, up, service, mcp, audit"
    )
    refusal = ServiceRefusal(case, case, message=case, data={"hint": case}, retry_after=case)
    assert refusal.base_url == expected_url
    assert str(refusal) == (
        f"crawlutron service answered None at {expected_url}: [REDACTED] (Retry-After: [REDACTED])"
    )
    error = render_error(DomainError(400, "bad_request", case, {"hint": case}), ErrorDoor.MCP)
    assert error.message == "[REDACTED]"
    assert error.details == {"hint": "[REDACTED]"}


@pytest.mark.parametrize(
    ("case", "expected_url", "expected_webhook"),
    [
        ("https://user%3ASECVAL9%40host/x", "https://[REDACTED]/x", "https://[REDACTED]/[REDACTED]"),
        ("https://u%3Ap%40h/x", "https://[REDACTED]/x", "https://[REDACTED]/[REDACTED]"),
        ("https://e.test/u%3Av%40h/x", "https://e.test/[REDACTED]", "https://e.test/[REDACTED]"),
        (
            "https://u:a;b@evil.example/x",
            "https://[REDACTED]@evil.example/x",
            "https://[REDACTED]@evil.example/[REDACTED]",
        ),
        ("https://host/u:a;b@evil.example/x", "https://host/[REDACTED]", "https://host/[REDACTED]"),
        ("https://u%3Av%3Bx%40host.example/x", "https://[REDACTED]/x", "https://[REDACTED]/[REDACTED]"),
        ("https://host/u%3Av%3Bx%40evil.example/x", "https://host/[REDACTED]", "https://host/[REDACTED]"),
        (
            "https://e.test/p?next=token=SECRET",
            "https://e.test/p?[REDACTED]",
            "https://e.test/[REDACTED]?[REDACTED]",
        ),
        ("https://e.test/next=token=SECRET", "https://e.test/[REDACTED]", "https://e.test/[REDACTED]"),
        (
            "https://user&colon;SECVAL9&commat;host/x",
            "https://[REDACTED]/x",
            "https://[REDACTED]/[REDACTED]",
        ),
        (
            "https://u&colon;v&semi;x&commat;host.example/x",
            "https://[REDACTED]/x",
            "https://[REDACTED]/[REDACTED]",
        ),
        (
            "https://host/u&colon;v&semi;x&commat;evil.example/x",
            "https://host/[REDACTED]",
            "https://host/[REDACTED]",
        ),
    ],
)
def test_encoded_and_entity_userinfo_leaks_fail_closed_across_every_door(
    case: str, expected_url: str, expected_webhook: str
) -> None:
    """Kills mutant: raw-only authority/path userinfo checks leaking encoded credentials."""
    _assert_masked_doors(case, expected_url)
    watch = watch_for(case).model_copy(update={"webhook_url": case})
    assert watch.redacted_url() == expected_url
    assert watch.model_dump()["url"] == expected_url
    assert watch.model_dump()["webhook_url"] == expected_webhook
    assert "SECVAL9" not in watch.model_dump_json()
    decision = PolicyDecision(url=case, verdict="denied", rule=PolicyRule.SCOPE)
    assert decision.url == expected_url


@pytest.mark.parametrize(
    ("token", "reason"),
    [
        ("https://user%3ASECVAL9%40host:bad/x", "its port is not a number"),
        ("https://u%3Ap%40h:bad/x", "its port is not a number"),
        ("https://e.test:bad/u%3Av%40h/x", "its port is not a number"),
        ("https://user&colon;SECVAL9&commat;host:bad/x", "its port is not a number"),
        (
            "https://u:a;b@evil.example:bad/x",
            "URLs carrying userinfo are refused; pass credentials with --key",
        ),
        ("https://host:bad/u:a;b@evil.example/x", "its port is not a number"),
        ("https://u%3Av%3Bx%40host.example:bad/x", "its port is not a number"),
        ("https://host:bad/u%3Av%3Bx%40evil.example/x", "its port is not a number"),
        ("https://u&colon;v&semi;x&commat;host.example:bad/x", "its port is not a number"),
        ("https://host:bad/u&colon;v&semi;x&commat;evil.example/x", "its port is not a number"),
        ("https://e.test:bad/p?next=token=SECRET", "its port is not a number"),
    ],
)
def test_cli_refusal_encoded_userinfo_message_is_exact(token: str, reason: str) -> None:
    """Kills mutant: CLI refusal echo carrying encoded authority or path userinfo."""
    from crawlutron_cli.dispatch import crawl_url

    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert str(caught.value) == f"not a crawl URL: '[REDACTED]'; {reason}"


@pytest.mark.parametrize(
    "host",
    [
        "auth.example.com",
        "token.example.com",
        "codecov.io",
        "code.example.com",
        "secret.example.com",
        "monkey.example.com",
        "password.example.com",
    ],
)
def test_quiet_host_labels_stay_byte_identical_across_every_door(host: str) -> None:
    """Kills mutant: scanning plain DNS host labels as secret vocabulary (P1-A)."""
    url = f"https://{host}/path?q=hello"
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        assert redact_url(url, sink=sink) == url
    assert redact_urls_in_text(url) == url
    assert mask_urls_for_display(url) == url
    assert redacted_text(url) == url
    assert usage_error(url) == (
        f"crawlutron: unknown command '{url}'; valid commands: crawl, admit, up, service, mcp, audit"
    )
    refusal = ServiceRefusal(url, url, message=url, data={"hint": url}, retry_after=url)
    assert refusal.base_url == url
    assert refusal.message == url
    assert refusal.detail == url
    assert str(refusal) == f"crawlutron service answered None at {url}: {url} (Retry-After: {url})"
    assert refusal.data == {"hint": url}
    error = render_error(DomainError(400, "bad_request", url, {"hint": url}), ErrorDoor.MCP)
    assert error.message == url
    assert error.details == {"hint": url}
    watch = watch_for(url)
    assert watch.redacted_url() == url
    assert watch.model_dump()["url"] == url
    decision = PolicyDecision(url=url, verdict="denied", rule=PolicyRule.SCOPE)
    assert decision.url == url
    assert WebhookTarget.admit(url, host_policy=_POLICY).delivery_url() == url
    html = (
        f'<a href="{url}">x</a><meta property="og:url" content="{url}">'
        f'<meta property="og:image" content="{url}">'
    ).encode()
    result = extract(html, "text/html", url=url)
    assert result.markdown == f"[x]({url})"
    assert str(result.links[0]) == url
    assert result.metadata["og_url"] == url
    assert result.metadata["og_image"] == url


@pytest.mark.parametrize(
    "case",
    [
        "https://host/u:CANARY7?@evil.example/x",
        "https://host/u:CANARY7#@evil.example/x",
        "https://host?u:CANARY7#@evil.example",
        "https://u:CANARY7?@evil.example/x",
        "https://u:CANARY7/@evil.example/x",
        "https://host/u%3ACANARY7?v%40evil.example/x",
        "https://host/x:y?CANARY7@evil",
    ],
)
def test_cross_component_userinfo_fails_closed_across_every_door(case: str) -> None:
    """Kills mutant: cross-component userinfo leaking through any door (P1-1)."""
    _assert_masked_doors(case, "<unparseable-url>")
    watch = watch_for(case)
    assert watch.redacted_url() == "<unparseable-url>"
    assert watch.model_dump()["url"] == "<unparseable-url>"
    decision = PolicyDecision(url=case, verdict="denied", rule=PolicyRule.SCOPE)
    assert decision.url == "<unparseable-url>"
    html = (
        f'<a href="{case}">l</a><iframe src="{case}"></iframe><form action="{case}"></form>'
        f'<meta property="og:url" content="{case}">'
    ).encode()
    result = extract(html, "text/html", url="https://doc.example/page")
    assert result.markdown == "[l]([REDACTED])"
    assert result.links == []
    assert result.frames[0]["src"] == "[REDACTED]"
    assert result.forms[0]["action"] == "[REDACTED]"
    assert result.metadata["og_url"] == "<unparseable-url>"


def test_base_regression_cross_query_at_is_masked_like_base() -> None:
    """Base regression: masked_text masked CANARY7 before @; head fails closed equally."""
    from crawlutron.console import redacted_text

    assert redacted_text("https://host/x:y?CANARY7@evil") == "[REDACTED]"
