"""The same bounded component chokepoint closes every CLI/MCP/service leak door (#2435)."""

from __future__ import annotations

import pytest

from crawlutron.config.settings_cache import SettingsStore, install_settings_store
from crawlutron.console import redacted_text
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service.error_rendering import ErrorDoor, render_error
from crawlutron.service.errors import DomainError
from crawlutron_cli.__main__ import EXIT_USAGE, main
from crawlutron_cli.dispatch import crawl_url, usage_error
from crawlutron_mcp.tool_results import bounded_echo, validation_message
from crawlutron_mcp.transport import ServiceRefusal
from crawlutron_service import __main__ as service_main
from safe_url.host_policy import HostPolicy
from safe_url.secret_name_opinion import NameSink

_CANARY = "SECRETVAL"
_VALID = "crawl, admit, up, service, mcp, audit"
_TAIL = "pass http(s)://host or a bare host.tld"
_TOKENS = (
    ("notaurl?next=%253Ftoken%253DSECRETVAL", "notaurl?[REDACTED]"),
    ("notaurl?x%3Btoken%3DSECRETVAL=1", "notaurl?[REDACTED]"),
    ("notaurl?q=a%3Dtoken%3DSECRETVAL", "notaurl?[REDACTED]"),
    ("notaurl/p;token=SECRETVAL", "notaurl/p;token=[REDACTED]"),
    ("notaurl/p%3Btoken%3DSECRETVAL", "[REDACTED]"),
    ("notaurl#next=%253Ftoken%253DSECRETVAL", "notaurl#[REDACTED]"),
    ("notaurl?a=1&amp;token&=SECRETVAL", "notaurl?[REDACTED]"),
    ("notaurl?token;=SECRETVAL", "notaurl?token;=[REDACTED]"),
    ("notaurl?token;%3DSECRETVAL", "notaurl?[REDACTED]"),
    ("token=SECRETVAL", "token=[REDACTED]"),
    ("password=SECRETVAL", "password=[REDACTED]"),
    ("api_key=SECRETVAL", "api_key=[REDACTED]"),
    ("secret=SECRETVAL", "secret=[REDACTED]"),
    ("notaurl/token=SECRETVAL", "notaurl/token=[REDACTED]"),
    ("token=SECRETVAL;page=2", "token=[REDACTED];page=2"),
)
_URLS = (
    ("https://e.test/p?next=%253Ftoken%253DSECRETVAL", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?x%3Btoken%3DSECRETVAL=1", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=a%3Dtoken%3DSECRETVAL", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p;token=SECRETVAL", "https://e.test/p;token=[REDACTED]"),
    ("https://e.test/p%3Btoken%3DSECRETVAL", "https://e.test/[REDACTED]"),
    ("https://e.test/p#next=%253Ftoken%253DSECRETVAL", "https://e.test/p"),
    ("https://e.test/p?a=1&amp;token&=SECRETVAL", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?token;=SECRETVAL", "https://e.test/p?token;=[REDACTED]"),
)


def test_cli_refusal_usage_and_main_stderr_mask_every_leak_token(capsys) -> None:
    """Kills mutant: any CLI door bypasses the shared component closure."""
    for token, shown in _TOKENS:
        with pytest.raises(ValueError) as caught:
            crawl_url(token)
        assert str(caught.value) == f"not a crawl URL: {shown!r}; {_TAIL}"
        assert usage_error(token) == f"crawlutron: unknown command {shown!r}; valid commands: {_VALID}"
        assert main([token]) == EXIT_USAGE
        assert capsys.readouterr().err == f"crawlutron: unknown command {shown!r}; valid commands: {_VALID}\n"
        assert _CANARY not in shown


def test_console_redacted_text_masks_every_url_leak_for_both_sinks() -> None:
    """Kills mutant: console.redacted_text delegates only userinfo or only one sink."""
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        for url, shown in _URLS:
            expected = f"{shown}#[REDACTED]" if "#" in url else shown
            out = redacted_text(url, sink=sink)
            assert out == expected, (url, sink, out)
            assert redacted_text(out, sink=sink) == out
            assert _CANARY not in out


def test_mcp_relay_error_and_validation_mask_every_url_leak() -> None:
    """Kills mutant: ServiceRefusal/render_error/validation_message bypass the shared seam."""
    for url, shown in _URLS:
        assert str(ServiceRefusal(url, "detail")) == (f"crawlutron service unreachable at {shown}: detail")
        rendered = render_error(DomainError(400, "bad_request", url), ErrorDoor.MCP)
        assert rendered.message == shown
        assert validation_message(ValueError(f"see {url}")) == f"see {shown}"
        assert _CANARY not in str(ServiceRefusal(url, "detail"))


def _service_refusal_stderr(monkeypatch, capsys, path: str) -> str:
    """Seed a fresh settings store and return the service's policy-refusal stderr."""
    install_settings_store(SettingsStore())
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", path)
    assert service_main.main([]) == EXIT_USAGE
    return capsys.readouterr().err


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (
            "/nonexistent?next=%253Ftoken%253DSECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent?[REDACTED]: "
            "policy files are TOML, not extensionless; rename nonexistent?[REDACTED] to "
            "nonexistent?[REDACTED]\n",
        ),
        (
            "/nonexistent/p%3Btoken%3DSECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /[REDACTED]: "
            "policy files are TOML, not extensionless; rename [REDACTED] to [REDACTED]\n",
        ),
        (
            "/nonexistent/p;token=SECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent/p;token=[REDACTED]: "
            "policy files are TOML, not extensionless; rename p;token=[REDACTED] to "
            "p;token=[REDACTED]\n",
        ),
        (
            "/nonexistent#next=%253Ftoken%253DSECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent#[REDACTED]: "
            "policy files are TOML, not extensionless; rename nonexistent#[REDACTED] to "
            "nonexistent#[REDACTED]\n",
        ),
        (
            "/nonexistent?a=1&amp;token&=SECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent?[REDACTED]: "
            "policy files are TOML, not extensionless; rename nonexistent?[REDACTED] to "
            "nonexistent?[REDACTED]\n",
        ),
        (
            "/nonexistent?token;=SECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent?token;=[REDACTED]: "
            "policy files are TOML, not extensionless; rename nonexistent?token;=[REDACTED] to "
            "nonexistent?token;=[REDACTED]\n",
        ),
        (
            "/nonexistent/token=SECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent/token=[REDACTED]: "
            "policy files are TOML, not extensionless; rename token=[REDACTED] to token=[REDACTED]\n",
        ),
        (
            "/nonexistent/p/token=SECRETVAL",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent/p/token=[REDACTED]: "
            "policy files are TOML, not extensionless; rename token=[REDACTED] to token=[REDACTED]\n",
        ),
        (
            "/nonexistent/token=SECRETVAL;page=2",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent/token=[REDACTED];page=2: "
            "policy files are TOML, not extensionless; rename token=[REDACTED];page=2 to "
            "token=[REDACTED];page=2.toml\n",
        ),
    ],
)
def test_service_policy_refusal_masks_every_encoded_leak_path(monkeypatch, capsys, path, expected) -> None:
    """Kills mutant: crawlutron-service prints raw policy path bytes to stderr."""
    assert _service_refusal_stderr(monkeypatch, capsys, path) == expected
    assert _CANARY not in expected


def test_cli_argparse_and_base_url_errors_mask_free_text_pairs(capsys) -> None:
    """Kills mutant: argparse/base-url refusals bypass the free-text pair chokepoint."""
    assert main(["https://ok.example/p?q=hello", "--base-url", "token=SECRETVAL"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        "invalid base URL 'token=[REDACTED]': scheme must be http or https "
        "(for example http://127.0.0.1:8765)\n"
    )
    for flag, kind in (("--max-pages", "int"), ("--poll-interval", "float")):
        assert main(["https://ok.example/p?q=hello", flag, "token=SECRETVAL"]) == EXIT_USAGE
        assert capsys.readouterr().err.splitlines()[-1] == (
            f"crawlutron: error: argument {flag}: invalid {kind} value: 'token=[REDACTED]'"
        )


def test_mcp_services_mask_free_text_pairs_in_every_field_and_echo_prefix() -> None:
    """Kills mutant: MCP relay/render/validation/echo drop free-text pair masking."""
    rows = (
        ("token=SECRETVAL", "token=[REDACTED]", "token=[RED"),
        ("/p/token=SECRETVAL", "/p/token=[REDACTED]", "/p/token=["),
        ('{"error":"token=SECRETVAL"}', '{"error":"token=[REDACTED]"}', '{"error":"'),
    )
    for text, shown, echo in rows:
        assert str(ServiceRefusal(text, "detail")) == f"crawlutron service unreachable at {shown}: detail"
        rendered = render_error(DomainError(400, "bad_request", text), ErrorDoor.MCP)
        assert rendered.message == shown
        assert validation_message(ValueError(text)) == shown
        assert bounded_echo(text) == echo
        assert "SECRETVAL" not in echo


def test_webhook_admission_shares_the_component_predicate_on_encoded_queries() -> None:
    """Kills mutant: admission decodes once while redaction fails closed on structure."""
    policy = HostPolicy.unrestricted()
    for query in (
        "next=%253Ftoken%253DSECRETVAL",
        "x%3Btoken%3DSECRETVAL=1",
        "q=a%3Dtoken%3DSECRETVAL",
        "a=1&amp;token&=SECRETVAL",
    ):
        with pytest.raises(ValueError) as caught:
            WebhookTarget.admit(f"https://receiver.example/hook?{query}", host_policy=policy)
        assert str(caught.value) == (
            "webhook URL query parameter '[REDACTED]' carries credential-shaped vocabulary "
            "and is refused; webhook auth is policy credentials, never URL params"
        )
        assert _CANARY not in str(caught.value)
    target = WebhookTarget.admit("https://receiver.example/hook?q=%2520", host_policy=policy)
    assert target.delivery_url() == "https://receiver.example/hook?q=%2520"
