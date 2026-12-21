"""Dispatch disambiguation for the top-level ``crawlutron`` command.

Known subcommands win; a bare token crawls only when it parses as a URL;
anything else is a usage error naming the closest valid command, never dialed.
"""

from __future__ import annotations

import json

import httpx
import pytest

from crawlutron_cli.__main__ import EXIT_SUCCESS, EXIT_USAGE, main
from crawlutron_cli.client import CrawlClient
from crawlutron_cli.dispatch import crawl_url

URL = "https://example.com/page"


class _RecordingTransport:
    """A transport that records every request and answers a crawl envelope."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.dumps({"request_id": "r1", "success": True, "results": []}).encode()
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})


def _main_with_client(argv: list[str], client: CrawlClient, monkeypatch) -> int:
    """Run main() with the production crawl path bound to ``client``."""
    import functools

    import crawlutron_cli.__main__ as cli

    monkeypatch.setattr(cli, "run_crawl", functools.partial(cli.run_crawl, client=client))
    return main(argv)


def _refused(argv: list[str], monkeypatch, capsys) -> tuple[int, str, list[httpx.Request]]:
    """main(argv) with the production client bound: returns (code, stderr, requests)."""
    recording = _RecordingTransport()
    with httpx.Client(transport=httpx.MockTransport(recording.handler)) as http_client:
        client = CrawlClient(
            base_url="http://service.example", api_key=None, timeout=300.0, client=http_client
        )
        code = _main_with_client(argv, client, monkeypatch)
    return code, capsys.readouterr().err, recording.requests


def _routed(argv: list[str], monkeypatch, target: str) -> list[list[str]]:
    """Route ``main(argv)`` through a recording stub and return the argv it passed."""
    calls: list[list[str]] = []

    def record(passed: list[str]) -> int:
        calls.append(list(passed))
        return EXIT_SUCCESS

    monkeypatch.setattr(f"crawlutron_cli.__main__.{target}", record)
    assert main(argv) == EXIT_SUCCESS
    return calls


def test_unknown_token_that_is_not_a_url_is_a_usage_error_without_dialing(monkeypatch, capsys):
    """`crawlutron keys` is a usage error: no request is sent, no service is dialed."""
    code, stderr, requests = _refused(["keys"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == [], "a non-URL token must never reach the service"
    assert "valid commands: crawl, admit, up, service, mcp, audit" in stderr, stderr


def test_scheme_url_routes_to_crawl(monkeypatch):
    """A scheme-bearing token is the bare-URL convenience: it crawls."""
    assert _routed([URL], monkeypatch, "run_crawl") == [[URL]]


def test_host_tld_token_routes_to_crawl(monkeypatch):
    """A host.tld-shaped token parses as a URL and crawls."""
    assert _routed(["example.com/page"], monkeypatch, "run_crawl") == [["example.com/page"]]


def test_up_is_a_subcommand_not_a_url(monkeypatch):
    """`crawlutron up` dispatches to the deployment door, never to crawl."""
    assert _routed(["up", "--tag", "1.2.3"], monkeypatch, "run_up") == [["--tag", "1.2.3"]]


def test_crawl_spelling_passes_only_the_rest(monkeypatch):
    """The explicit `crawlutron crawl <url>` spelling drops its own name."""
    assert _routed(["crawl", URL], monkeypatch, "run_crawl") == [[URL]]


def test_admit_is_a_subcommand_that_passes_its_raw_url(monkeypatch):
    """`crawlutron admit <url>` dispatches to the admit door with the URL verbatim."""
    assert _routed(["admit", URL], monkeypatch, "run_admit") == [[URL]]
    assert _routed(["admit", "ftp://example.com/file"], monkeypatch, "run_admit") == [
        ["ftp://example.com/file"]
    ]


def test_service_up_reaches_the_deployment_door(monkeypatch):
    """`crawlutron service up` keeps dispatching to the deployment door."""
    assert _routed(["service", "up", "--tag", "1.2.3"], monkeypatch, "run_up") == [["--tag", "1.2.3"]]


def test_mcp_delegates_the_remaining_args_to_the_mcp_app_main(monkeypatch):
    """Mutant killed: dropping the rest, keeping the `mcp` word, or hardcoding a zero exit."""
    import crawlutron_mcp_app.__main__ as mcp_app

    calls: list[list[str]] = []

    def record(argv: list[str]) -> int:
        calls.append(list(argv))
        return 7

    monkeypatch.setattr(mcp_app, "main", record)
    assert main(["mcp", "--base-url", "http://127.0.0.1:8765"]) == 7
    assert main(["mcp"]) == 7
    assert calls == [["--base-url", "http://127.0.0.1:8765"], []]


def test_help_lists_the_mcp_subcommand_and_its_flags(capsys):
    """The no-argv help echoes the `crawlutron mcp` usage line, flags included."""
    assert main([]) == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "crawlutron mcp [--base-url URL] [--api-key KEY]" in stderr, stderr


def test_a_near_neighbor_of_mcp_names_mcp(monkeypatch, capsys):
    """`crawlutron mc` is a usage error: the valid-command echo lists mcp and suggests it."""
    code, stderr, requests = _refused(["mc"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []
    assert "did you mean 'mcp'? valid commands: crawl, admit, up, service, mcp, audit" in stderr, stderr


def test_leading_flag_reaches_the_crawl_parser(monkeypatch, capsys):
    """`crawlutron --help` is parsed by the crawl parser, not refused as a token."""
    code = main(["--help"])
    assert code == EXIT_SUCCESS
    assert capsys.readouterr().out


def test_bare_token_with_no_match_names_the_valid_commands(monkeypatch, capsys):
    """A non-URL token with no near neighbor lists the valid commands."""
    code, stderr, requests = _refused(["zzz"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []
    assert all(name in stderr for name in ("crawl", "up", "service", "mcp", "audit")), stderr


def test_near_neighbor_names_the_closest_command(monkeypatch, capsys):
    """`crawlutron upd` is a usage error that names `up` as the closest command."""
    code, stderr, requests = _refused(["upd"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []
    assert "did you mean 'up'" in stderr, stderr


def test_host_tld_requires_a_real_tld_not_a_single_label(monkeypatch, capsys):
    """`crawlutron keys` (single label, no TLD shape) stays a usage error."""
    code, _stderr, requests = _refused(["keys"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []


def test_uppercase_token_is_neither_subcommand_nor_url(monkeypatch, capsys):
    """Dispatch is exact-match: `crawlutron UP` is a usage error, not `up`."""
    code, _stderr, requests = _refused(["UP"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []


def test_top_level_userinfo_url_names_the_key_remedy_without_a_credential(capsys):
    """Mutant killed: masking a userinfo refusal as an unknown command with no remedy."""
    assert main(["https://user:s3cret@example.com"]) == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "URLs carrying userinfo are refused; pass credentials with --key" in stderr, stderr
    assert "unknown command" not in stderr, stderr
    assert "s3cret" not in stderr, stderr


def test_a_non_url_token_at_top_level_still_names_unknown_command(capsys):
    """The userinfo remedy does not turn a plain non-URL token into a URL refusal."""
    assert main(["notaurl"]) == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "unknown command 'notaurl'" in stderr, stderr
    assert "--key" not in stderr, stderr


def test_other_schemes_are_not_crawl_urls(monkeypatch, capsys):
    """ftp:/ file:/ javascript:/ tokens are not bare crawl URLs."""
    code, _stderr, requests = _refused(["ftp://example.com/file"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []


def test_scheme_without_host_is_not_a_url(monkeypatch, capsys):
    """`https:` alone parses no host, so it is a usage error, not a crawl."""
    code, _stderr, requests = _refused(["https:"], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []


@pytest.mark.parametrize(
    "token",
    [
        "10.0.0.1",
        "1.2",
        "version",
        "-x",
        "UP",
        "ftp://example.com/file",
        "https:",
        "keys",
        "@evil.com",
        "exa mple.com",
        "user@host.com",
        "host..com",
        "example.com:bad",
    ],
)
def test_tokens_that_must_refuse_never_dial(monkeypatch, capsys, token):
    """Every refusal-bound token shape leaves the network untouched."""
    code, _stderr, requests = _refused([token], monkeypatch, capsys)
    assert code == EXIT_USAGE
    assert requests == []


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("example.com", "https://example.com"),
        ("example.com:8080", "https://example.com:8080"),
        ("sub.example.co.uk:443/path?q=1", "https://sub.example.co.uk:443/path?q=1"),
        ("http://example.com", "http://example.com"),
        ("https://example.com:8080/x", "https://example.com:8080/x"),
        ("https://mastodon.social/@user", "https://mastodon.social/@user"),
        ("https://example.com/?email=user@example.com", "https://example.com/?email=user@example.com"),
        ("example.com/path@2x", "https://example.com/path@2x"),
        ("http://example.com.", "http://example.com."),
        ("example.com.", "https://example.com."),
    ],
)
def test_admitted_tokens_normalize_to_a_dialable_url(token, expected):
    """The one shape rule: scheme-bearing http(s) is kept, a bare host.tld gets https."""
    assert crawl_url(token) == expected


@pytest.mark.parametrize(
    "token",
    [
        "@evil.com",
        "exa mple.com",
        "user@host.com",
        "host..com",
        "example.com:bad",
        "example.com:99999",
        "example.com:0",
        "http://",
        "http://example.com:bad",
        "http://host..com",
        "http://host..com.",
        "https://user:pass@host",
        "ftp://example.com",
        "https:",
        "10.0.0.1",
        "1.2",
        "keys",
        "example",
        "mailto:x",
    ],
)
def test_refused_tokens_raise_a_shape_error(token):
    """Refusal is the shape rule's, not a downstream service 422."""
    with pytest.raises(ValueError):
        crawl_url(token)


def test_a_userinfo_refusal_never_echoes_the_credential():
    """The refusal names the rule, not the secret it was handed."""
    with pytest.raises(ValueError) as caught:
        crawl_url("http://user:secret@example.com")
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    "token",
    [
        "ftp://user:secret@example.com",
        "http://user:secret@host..com",
        "http://user:secret@",
        "user:secret@host..com",
    ],
)
def test_every_shape_refusal_masks_authority_userinfo(token):
    """No-echo is the door's property: it cannot depend on which check fires first."""
    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert "secret" not in str(caught.value), str(caught.value)


@pytest.mark.parametrize(
    "token",
    [
        "ftp://user:secret@example.com",
        "http://user:secret@host..com",
        "http://user:secret@",
        "http://user:secret@example.com",
    ],
)
def test_the_argparse_refusal_line_never_carries_a_credential(capsys, token):
    """The crawl positional's stderr line is the same door, so it masks too."""
    assert main(["crawl", token]) == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "[REDACTED]" in stderr, stderr
    assert "secret" not in stderr, stderr


def test_the_whitespace_refusal_is_fixed_text():
    """Pinned: the whitespace message names no token, so it can never echo one."""
    with pytest.raises(ValueError) as caught:
        crawl_url("exa mple.com")
    assert str(caught.value) == "not a crawl URL: it contains whitespace"


def test_a_refusal_quotes_the_token_faithfully_except_its_credential():
    """Only userinfo is masked: the query is quoted as written; safe_url's redaction
    composition (diagnostic_text) drops URL fragments from the echoed token."""
    with pytest.raises(ValueError) as caught:
        crawl_url("http://host..com/x?y=1#frag")
    assert str(caught.value) == "not a crawl URL: 'http://host..com/x?y=1'; its host is not a name"


@pytest.mark.parametrize(
    "token",
    [
        "ftp://user:secret@example.com",
        "user:secret@host.com",
        "http://user:secret@host..com",
        "user:secret@host..com",
        "user:secret@ftp://example.com",
        "user:secret@http://example.com",
        "http://host user:secret@evil.com",
        "http://host\tuser:secret@evil.com",
        "http://host\nuser:secret@evil.com",
        "http://host\u00a0user:secret@evil.com",
        "user secret@host",
        "user:secret @host",
        "user:secret  @host",
        "user: sec ret @host",
        "user:secret\t@host",
        "user:secret\n@host",
        "user:secret\u00a0@host",
    ],
)
def test_the_usage_error_line_never_carries_a_credential(capsys, token):
    """The top-level convenience refusal is the same no-echo door as the crawl one."""
    assert main([token]) == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "[REDACTED]" in stderr, stderr
    assert "secret" not in stderr, stderr


def test_authority_userinfo_refuses_while_a_path_at_is_admitted():
    """The discriminator: '@' in the authority is userinfo; '@' in a path is not."""
    with pytest.raises(ValueError, match="userinfo"):
        crawl_url("https://user:pass@host.example")
    assert crawl_url("https://host.example/@user") == "https://host.example/@user"
    assert crawl_url("https://host.example/?email=user@example.com") == (
        "https://host.example/?email=user@example.com"
    )


def test_the_up_parser_refusal_masks_operator_values(capsys):
    """`up` builds its parser in core; it is the same safe door."""
    with pytest.raises(SystemExit):
        main(["up", "user:secret@host"])
    stderr = capsys.readouterr().err
    assert "[REDACTED]" in stderr, stderr
    assert "secret" not in stderr, stderr


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["http://example.com", "user:secret@host"], "unrecognized arguments"),
        (["http://example.com", "--max-pages", "user:secret@host.com"], "invalid int value"),
        (["http://example.com", "--max-pages", "user:secret @host"], "invalid int value"),
        (["http://example.com", "--output", "user:secret@host"], "invalid choice"),
    ],
)
def test_argparse_refusals_mask_operator_values(capsys, argv, expected):
    """One safe parser covers every argparse refusal shape, not only the token door."""
    assert main(argv) == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert expected in stderr, stderr
    assert "[REDACTED]" in stderr, stderr
    assert "secret" not in stderr, stderr


def test_help_still_prints_and_exits_successfully(capsys):
    """`crawlutron --help` keeps its exit code and its help text."""
    assert main(["--help"]) == EXIT_SUCCESS
    assert capsys.readouterr().out
