"""Door matrix for the one redaction chokepoint (#2386, #2435): CLI, MCP, metadata, admission."""

from __future__ import annotations

import pytest

from crawlutron_extract import extract
from safe_url.host_policy import HostPolicy
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_url
from tests._redaction_helpers import watch_for

_CANARY = "SECRETVAL"
_POLICY = HostPolicy.unrestricted()

_HOSTILE_TOKENS = (
    "token=SECRETVAL",
    "notaurl?token=SECRETVAL",
    "notaurl?to%ken=SECRETVAL",
    "notaurl?token%zz=SECRETVAL",
    "notaurl?%ztoken=SECRETVAL",
    "notaurl?to%25ken=SECRETVAL",
    "notaurl?to%2Fken=SECRETVAL",
    "notaurl?to%3Dken=SECRETVAL",
    "notaurl?tok&#x65;n=SECRETVAL",
    "notaurl?&token;=SECRETVAL",
    "notaurl?token;=SECRETVAL",
    "notaurl?token=;SECRETVAL",
    "notaurl/p;token=SECRETVAL",
    "notaurl/p%3Btoken%3DSECRETVAL",
    "notaurl?next=%253Ftoken%253DSECRETVAL",
    "notaurl?q=token%3DSECRETVAL+def",
    "token%zz=SECRETVAL",
    "%z" * 4 + "token=SECRETVAL",
    "notaurl?token=SECRETVAL?tail&page=2",
    "a=1&token=SECRETVAL?tail&page=2",
    "x/token=SECRETVAL?tail",
    "x#token=SECRETVAL?tail",
    "ftp://h/p?token=SECRETVAL?tail",
)


def test_cli_refusal_and_usage_doors_mask_every_hostile_token(capsys) -> None:
    """Kills mutant: any CLI refusal/usage door bypassing the shared whole-token mask."""
    from crawlutron_cli.__main__ import EXIT_USAGE, main
    from crawlutron_cli.dispatch import crawl_url, usage_error

    for token in _HOSTILE_TOKENS:
        with pytest.raises(ValueError) as caught:
            crawl_url(token)
        refusal = str(caught.value)
        assert refusal.startswith("not a crawl URL: '[REDACTED]'; "), refusal
        usage = usage_error(token)
        assert usage == (
            "crawlutron: unknown command '[REDACTED]'; valid commands: crawl, admit, up, service, mcp, audit"
        ), usage
        assert main([token]) == EXIT_USAGE
        stderr = capsys.readouterr().err
        assert stderr.strip() == usage, stderr


def test_cli_argparse_and_echo_doors_mask_hostile_values(capsys, monkeypatch) -> None:
    """Kills mutant: argparse/base-url refusals or echoed bodies carrying raw secret tokens."""
    import io
    import sys

    from crawlutron_cli.__main__ import EXIT_USAGE, main
    from crawlutron_cli.output import echo_status, redacted_line

    for token in ("token=SECRETVAL", "notaurl?token=SECRETVAL", "to%ken=SECRETVAL"):
        assert redacted_line(token) == b"[REDACTED]"
        assert main(["https://ok.example/p?q=hello", "--max-pages", token]) == EXIT_USAGE
        stderr = capsys.readouterr().err
        assert stderr.splitlines()[-1] == (
            "crawlutron: error: argument --max-pages: invalid int value: [REDACTED]"
        )
        assert main(["https://ok.example/p?q=hello", "--base-url", token]) == EXIT_USAGE
        stderr = capsys.readouterr().err
        assert stderr == (
            "invalid base URL [REDACTED]: scheme must be http or https (for example http://127.0.0.1:8765)\n"
        )

    capture = io.StringIO()
    monkeypatch.setattr(sys, "stderr", capture)
    assert echo_status(500, b'{"error":"token=SECRETVAL"}') == 3
    assert capture.getvalue() == "[REDACTED]\n"


def test_mcp_refusal_render_validation_and_echo_mask_every_hostile_token() -> None:
    """Kills mutant: any MCP relay/render/validation/echo field bypassing the chokepoint."""
    from crawlutron.service.error_rendering import ErrorDoor, render_error
    from crawlutron.service.errors import DomainError, validation_refusal
    from crawlutron_mcp.tool_results import bounded_echo
    from crawlutron_mcp.transport import ServiceRefusal

    for token in _HOSTILE_TOKENS:
        refusal = ServiceRefusal(token, token, message=token, data={"hint": token}, retry_after=token)
        rendered = (
            f"{refusal} {refusal.base_url} {refusal.detail} {refusal.message} "
            f"{refusal.retry_after} {refusal.data}"
        )
        assert refusal.message == "[REDACTED]", refusal.message
        assert refusal.detail == "[REDACTED]", refusal.detail
        assert refusal.retry_after == "[REDACTED]", refusal.retry_after
        assert refusal.data == {"hint": "[REDACTED]"}, refusal.data
        expected_base = redact_url(token, sink=NameSink.CALLER_VISIBLE)
        assert refusal.base_url == expected_base, refusal.base_url
        assert rendered == (
            f"crawlutron service answered None at {expected_base}: [REDACTED] "
            f"(Retry-After: [REDACTED]) {expected_base} [REDACTED] [REDACTED] [REDACTED] "
            "{'hint': '[REDACTED]'}"
        )
        error = render_error(DomainError(400, "bad_request", token), ErrorDoor.MCP)
        assert error.message == "[REDACTED]", error.message
        assert validation_refusal(ValueError(token)).message == "Request validation failed"
        assert bounded_echo(token) == "[REDACTED]"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/p?token=SECRETVAL", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?to%ken=SECRETVAL", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?next=%253Ftoken%253DSECRETVAL", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p;token=SECRETVAL", "https://e.test/[REDACTED]"),
        ("https://e.test/p%3Btoken%3DSECRETVAL", "https://e.test/[REDACTED]"),
        ("//user:pass@host/p?token=SECRETVAL", "//[REDACTED]@host/p?[REDACTED]"),
        ("https://host;token=SECRETVAL", "https://[REDACTED]"),
        ("https://user%3ASECVAL9%40host/x", "https://[REDACTED]/x"),
        ("https://e.test/u%3Av%40h/x", "https://e.test/[REDACTED]"),
        ("https://user&colon;SECVAL9&commat;host/x", "https://[REDACTED]@host/x"),
        ("https://u:a;b@evil.example/x", "https://[REDACTED]@evil.example/x"),
        ("https://host/u:a;b@evil.example/x", "https://host/[REDACTED]"),
        ("https://u%3Av%3Bx%40host.example/x", "https://[REDACTED]/x"),
        ("https://host/u%3Av%3Bx%40evil.example/x", "https://host/[REDACTED]"),
        ("https://u&colon;v&semi;x&commat;host.example/x", "https://[REDACTED]@host.example/x"),
        ("https://host/u&colon;v&semi;x&commat;evil.example/x", "https://host/[REDACTED]"),
        ("https://e.test/p?next=token=SECRET", "https://e.test/p?[REDACTED]"),
        ("https://e.test/next=token=SECRET", "https://e.test/[REDACTED]"),
        ("/og.jpg?token=SECRETVAL", "/og.jpg?[REDACTED]"),
        ("/og.jpg?page=2", "https://e.test/og.jpg?page=2"),
        ("tw.jpg", "https://e.test/tw.jpg"),
        ("./tw.jpg", "https://e.test/tw.jpg"),
        ("../tw.jpg", "https://e.test/tw.jpg"),
        ("?page=2", "https://e.test/page?page=2"),
        ("#page=2", "https://e.test/page"),
        ("#token=SECRETVAL", "#[REDACTED]"),
    ],
)
def test_extraction_metadata_masks_every_hostile_source_shape(url: str, expected: str) -> None:
    """Kills mutant: og/twitter metadata bypassing the component door for any URL form."""
    html = (
        f'<meta property="og:url" content="{url}">'
        f'<meta property="og:image" content="{url}">'
        f'<meta name="twitter:image" content="{url}">'
    ).encode()
    metadata = extract(html, "text/html", url="https://e.test/page").metadata
    assert metadata["og_url"] == expected
    assert metadata["og_image"] == expected
    assert metadata["twitter_image"] == expected
    assert _CANARY not in metadata["og_url"]


_FREE_TEXT_METADATA = (
    ("tok&#x65;n=SECRETVAL", "[REDACTED]"),
    ("&token;=SECRETVAL", "[REDACTED]"),
    ("token;=SECRETVAL", "[REDACTED]"),
    ("token=;SECRETVAL", "[REDACTED]"),
)


@pytest.mark.parametrize(("content", "expected"), _FREE_TEXT_METADATA)
def test_extraction_metadata_masks_entity_and_free_text_pair_names(content: str, expected: str) -> None:
    """Kills mutant: entity/pair-shaped metadata content escaping the name predicate."""
    html = f'<meta property="og:url" content="{content}">'.encode()
    metadata = extract(html, "text/html", url="https://e.test/page").metadata
    assert metadata["og_url"] == expected
    assert _CANARY not in metadata["og_url"]


def _admission_refusal(url: str) -> str:
    from crawlutron.models.webhook_target import WebhookTarget

    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(url, host_policy=_POLICY)
    return str(caught.value)


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("token", "token"),
        ("api_key", "api_key"),
        ("to%ken", "[REDACTED]"),
        ("token%zz", "[REDACTED]"),
        ("%ztoken", "[REDACTED]"),
        ("to%25ken", "[REDACTED]"),
        ("to%2Fken", "[REDACTED]"),
        ("to%3Dken", "[REDACTED]"),
        ("%z" * 4 + "token", "[REDACTED]"),
        ("tok&#x65;n", "[REDACTED]"),
        ("token;", "[REDACTED]"),
        ("next=token=SECRET", "[REDACTED]"),
        ("next=token%3DSECRET", "[REDACTED]"),
    ],
)
def test_webhook_admission_refuses_every_hostile_query_name_without_echoing_value(
    name: str, shown: str
) -> None:
    """Kills mutant: admission decoding once while the redactor fails closed on encoding."""
    message = _admission_refusal(f"https://receiver.example/hook?{name}=SECRETVAL")
    expected = (
        f"webhook URL query parameter {shown!r} carries credential-shaped vocabulary"
        " and is refused; webhook auth is policy credentials, never URL params"
    )
    assert message == expected, message


@pytest.mark.parametrize(
    ("url", "location", "shown"),
    [
        ("https://host.example;token=SECRETVAL", "authority", "[REDACTED]"),
        ("https://host.example;token%3DSECRETVAL", "authority", "[REDACTED]"),
        ("https://user&colon;pass&commat;host.example;token=SECRETVAL", "authority", "[REDACTED]"),
        ("https://u%3Av%3Bx%40host.example/x", "authority", "[REDACTED]"),
        ("https://u&colon;v&semi;x&commat;host.example/x", "authority", "[REDACTED]"),
        ("https://receiver.example/hook#token=SECRETVAL", "fragment", "token"),
        ("https://receiver.example/hook#tok&#x65;n=SECRETVAL", "fragment", "[REDACTED]"),
    ],
)
def test_webhook_admission_typed_location_messages_are_exact(url: str, location: str, shown: str) -> None:
    """Kills mutant: authority/fragment scans collapsed into bare-string query wording."""
    message = _admission_refusal(url)
    expected = (
        f"webhook URL {location} {shown!r} carries credential-shaped vocabulary"
        " and is refused; webhook auth is policy credentials, never URL params"
    )
    assert message == expected, message


def test_webhook_admission_raw_userinfo_still_refuses_by_name() -> None:
    """Kills mutant: encoded authority scanning removing the raw userinfo refusal law."""
    message = _admission_refusal("https://user:pass@host.example/hook")
    assert message == "userinfo_refused", message


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("page=2", "https://receiver.example/hook?page=2"),
        ("q=hello%26world", "https://receiver.example/hook?q=hello%26world"),
        ("q=100%25", "https://receiver.example/hook?q=100%25"),
        ("q=%zz", "https://receiver.example/hook?q=%25zz"),
        ("q=hello%2fworld", "https://receiver.example/hook?q=hello%2Fworld"),
    ],
)
def test_webhook_admission_admits_quiet_queries_with_exact_delivery_url(query: str, expected: str) -> None:
    """Quiet row: ordinary encoded query values stay quiet with exact admitted bytes."""
    from crawlutron.models.webhook_target import WebhookTarget

    target = WebhookTarget.admit(f"https://receiver.example/hook?{query}", host_policy=_POLICY)
    assert target.delivery_url() == expected


def test_watch_state_and_policy_manifest_projections_mask_hostile_urls() -> None:
    """Kills mutant: WatchState/PolicyDecision serializers exposing query secrets."""
    from crawlutron.models.policy_manifest import PolicyDecision, PolicyRule
    from crawlutron.models.watch_state import WatchState

    url = "https://e.test/p?token=SECRETVAL"
    watch = WatchState(
        watch_id="w1",
        url=url,
        webhook_url="https://user:pass@e.test/hook?token=SECRETVAL",
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
    assert watch.redacted_url() == "https://e.test/p?[REDACTED]"
    dumped = watch.model_dump()
    assert dumped["url"] == "https://e.test/p?[REDACTED]"
    assert dumped["webhook_url"] == "https://[REDACTED]@e.test/[REDACTED]?[REDACTED]"
    assert _CANARY not in watch.model_dump_json() and _CANARY not in repr(watch)
    decision = PolicyDecision(url=url, verdict="denied", rule=PolicyRule.SCOPE)
    assert decision.url == "https://e.test/p?[REDACTED]"
    assert _CANARY not in decision.model_dump_json()
    poll_only = watch.model_copy(update={"webhook_url": None})
    assert poll_only.target(HostPolicy.unrestricted()) is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/p?q=1#section", "https://e.test/p?q=1#section"),
        ("https://e.test/p#page=2", "https://e.test/p#page=2"),
        ("https://e.test/p#token=SECVAL9", "https://e.test/p#[REDACTED]"),
        ("https://e.test/p?q=1#token=SECVAL9", "https://e.test/p?q=1#[REDACTED]"),
    ],
)
def test_watch_and_policy_projections_keep_quiet_fragments_and_mask_secret_ones(
    url: str, expected: str
) -> None:
    """Kills mutant: caller-visible projections dropping quiet fragments by default."""
    from crawlutron.models.policy_manifest import PolicyDecision, PolicyRule

    watch = watch_for(url)
    assert watch.redacted_url() == expected
    assert watch.model_dump()["url"] == expected
    decision = PolicyDecision(url=url, verdict="denied", rule=PolicyRule.SCOPE)
    assert decision.url == expected


def _nested_query(depth: int) -> str:
    encoded = "%3Ftoken%3DSECRET"
    for _ in range(depth - 1):
        encoded = "%25".join(encoded.split("%"))
    return "next=" + encoded


@pytest.mark.parametrize("depth", range(1, 13))
def test_nested_percent_depth_refuses_admission_and_masks_metadata(depth: int) -> None:
    """Kills mutant: nested percent pairs failing open in admission or metadata doors."""
    query = _nested_query(depth)
    expected = (
        "webhook URL query parameter '[REDACTED]' carries credential-shaped vocabulary"
        " and is refused; webhook auth is policy credentials, never URL params"
    )
    assert _admission_refusal(f"https://receiver.example/hook?{query}") == expected
    html = f'<meta property="og:url" content="https://e.test/p?{query}">'.encode()
    metadata = extract(html, "text/html", url="https://e.test/page").metadata
    assert metadata["og_url"] == "https://e.test/p?[REDACTED]"


def test_normalized_url_repr_and_caller_visible_redaction_share_the_chokepoint() -> None:
    """Kills mutant: NormalizedUrl repr or caller-visible sink using a second redaction path."""
    from safe_url import NormalizedUrl
    from safe_url.url_redaction import redact_url

    normalized = NormalizedUrl("https://e.test/p?token=SECRETVAL", policy=_POLICY)
    assert _CANARY not in repr(normalized)
    assert repr(normalized) == "NormalizedUrl('https://e.test/p?[REDACTED]')"
    assert redact_url(normalized.raw, sink=NameSink.CALLER_VISIBLE) == "https://e.test/p?[REDACTED]"
