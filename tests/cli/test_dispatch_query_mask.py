"""CLI refusal and usage lines mask query secret values, quiet text stays exact (#2435).

Every row asserts the whole emitted line; masking gaps and over-broad rewrites
fail by exact value. Diagnostic LOG text deliberately over-masks code/zipcode.
"""

from __future__ import annotations

import pytest

from crawlutron_cli.__main__ import EXIT_USAGE, main
from crawlutron_cli.dispatch import crawl_url, url_advice, usage_error
from tests._malformed_matrix import (
    MALFORMED_FORMS,
    QUIET_NAMES,
    REPEATED_KINDS,
    ROSTER_NAMES,
    repeated_name,
)

CANARY = "CANARY_VALUE"
VALID = "crawl, admit, up, service, mcp, audit"
RAISE_TAIL = "pass http(s)://host or a bare host.tld"


_CRAWL_USAGE = (
    "usage: crawlutron [-h] [-o {json,jsonl,ndjson,markdown,csv}]\n"
    "                  [--deep-crawl {none,bfs}] [--max-pages N] [--max-depth N]\n"
    "                  [--timeout N] [--max-retries N] [--strategy STRATEGY]\n"
    "                  [--extraction {full,document}] [--robots] [--no-robots]\n"
    "                  [--async] [--wait] [--poll-interval N] [--webhook URL]\n"
    "                  [--changed-since EPOCH] [--baseline-request-id ID]\n"
    "                  [--key KEY] [--base-url URL] [--trace] [--pretty]\n"
    "                  [--exit-on {none,partial,any}]\n"
    "                  url\n"
)
_UP_USAGE = (
    "usage: crawlutron up [-h] [--image IMAGE] [--tag TAG] [--yes] [--pull]\n"
    "                     [--no-docker] [--build] [--base-url BASE_URL]\n"
    "                     [--no-wait-for-health] [--health-timeout HEALTH_TIMEOUT]\n"
)


def _refusal_line(token: str) -> str:
    """The exact ``crawl_url`` host-shape refusal for one non-URL token."""
    return f"not a crawl URL: {token!r}; {RAISE_TAIL}"


def _usage_line(shown: str) -> str:
    """The exact unknown-command line for one shown token."""
    return f"crawlutron: unknown command '{shown}'; valid commands: {VALID}"


def _assert_usage_door(capsys, token: str, shown: str) -> None:
    """One token: direct usage text plus the exact main-door stderr line."""
    assert usage_error(token) == _usage_line(shown)
    assert main([token]) == EXIT_USAGE
    assert capsys.readouterr().err == f"{_usage_line(shown)}\n"


_PARTIAL_ROWS = (
    ("user:[REDACTED]@host", "[REDACTED]@host"),
    ("SECRETUSER:[REDACTED]@www.example.com", "[REDACTED]@www.example.com"),
)
_ADVICE_ROWS = (
    (
        f"https://user:secret@example.com?token={CANARY}",
        "not a crawl URL: 'https://[REDACTED]@example.com?token=[REDACTED]'; "
        "URLs carrying userinfo are refused; pass credentials with --key",
    ),
    (
        "https://user:secret@example.com",
        "not a crawl URL: 'https://[REDACTED]@example.com'; "
        "URLs carrying userinfo are refused; pass credentials with --key",
    ),
)


def _crawl_error(message: str) -> str:
    """The exact crawl-parser stderr: usage block plus one error line."""
    return f"{_CRAWL_USAGE}crawlutron: error: {message}\n"


@pytest.mark.parametrize("name", ROSTER_NAMES)
def test_crawl_url_refusal_masks_every_roster_secret_query_name(name):
    """Kills mutant: dropping query masking leaves the roster's secret value verbatim."""
    token = f"notaurl?{name}={CANARY}"
    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert str(caught.value) == _refusal_line(f"notaurl?{name}=[REDACTED]")


def _assert_cli_malformed(capsys, raw: str) -> None:
    """Refusal, direct usage and main-door stderr all show one masked raw name."""
    token = f"notaurl?{raw}={CANARY}"
    shown = f"notaurl?{raw}=[REDACTED]"
    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert str(caught.value) == _refusal_line(shown)
    _assert_usage_door(capsys, token, shown)


def _assert_cli_quiet(capsys, token: str) -> None:
    """A quiet refusal and usage line keep the whole token and its value exact."""
    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert str(caught.value) == _refusal_line(token)
    _assert_usage_door(capsys, token, token)


_MALFORMED_PAIRS = tuple((entry, form) for entry in ROSTER_NAMES for form in MALFORMED_FORMS)
_REPEATED_PAIRS = tuple((entry, kind) for entry in ROSTER_NAMES for kind in REPEATED_KINDS)
_QUIET_PAIRS = tuple((entry, form) for entry in QUIET_NAMES for form in MALFORMED_FORMS)
_QUIET_REPEATED_PAIRS = tuple((entry, kind) for entry in QUIET_NAMES for kind in REPEATED_KINDS)


@pytest.mark.parametrize(("name", "form"), _MALFORMED_PAIRS)
def test_every_malformed_form_masks_in_refusal_usage_and_stderr(capsys, name, form):
    """Every roster name and malformed form masks at all CLI doors."""
    _assert_cli_malformed(capsys, form.format(name=name))


@pytest.mark.parametrize(("name", "kind"), _REPEATED_PAIRS)
def test_every_roster_name_masks_repeated_percent_artifacts_at_cli_doors(capsys, name, kind):
    """Every roster name and repeated kind masks at k=1..12 at all CLI doors."""
    for k in range(1, 13):
        _assert_cli_malformed(capsys, repeated_name(name, kind, k))


@pytest.mark.parametrize(("name", "form"), _QUIET_PAIRS)
def test_quiet_names_in_malformed_percent_forms_stay_exact_at_cli_doors(capsys, name, form):
    """Quiet malformed names keep their value and line byte for byte at CLI doors."""
    _assert_cli_quiet(capsys, f"notaurl?{form.format(name=name)}={CANARY}")


@pytest.mark.parametrize(("name", "kind"), _QUIET_REPEATED_PAIRS)
def test_quiet_names_under_repeated_percent_artifacts_stay_exact_at_cli_doors(capsys, name, kind):
    """Quiet repeated artifacts keep their value exact at k=1..12 across CLI doors."""
    for k in range(1, 13):
        _assert_cli_quiet(capsys, f"notaurl?{repeated_name(name, kind, k)}={CANARY}")


@pytest.mark.parametrize("name", ROSTER_NAMES)
def test_direct_usage_error_masks_every_roster_secret_query_name(name):
    """Kills mutant: usage_error masking userinfo only echoes the query secret."""
    token = f"notaurl?{name}={CANARY}"
    assert usage_error(token) == (
        f"crawlutron: unknown command 'notaurl?{name}=[REDACTED]'; valid commands: {VALID}"
    )


@pytest.mark.parametrize("name", ["token", "api_key", "token%zz", "card_number%zz"])
def test_top_level_stderr_masks_query_secret_in_unknown_command(capsys, name):
    """The main door's unknown-command line masks the token and stays one exact line."""
    assert main([f"notaurl?{name}={CANARY}"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        f"crawlutron: unknown command 'notaurl?{name}=[REDACTED]'; valid commands: {VALID}\n"
    )


@pytest.mark.parametrize(("token", "shown"), _PARTIAL_ROWS)
def test_partial_marker_rows_keep_username_masked_at_both_doors(capsys, token, shown):
    """Kills mutant: a pre-masked marker must never excuse the username before it."""
    _assert_usage_door(capsys, token, shown)


def test_top_level_schemeless_userinfo_advice_keeps_prefix_without_remasking(capsys):
    """Kills mutant: a sealed schemeless userinfo advice line loses its prose prefix."""
    assert main(["user:secret@host"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        "crawlutron: not a crawl URL: '[REDACTED]@host'; "
        "URLs carrying userinfo are refused; pass credentials with --key\n"
    )


@pytest.mark.parametrize(("token", "expected"), _ADVICE_ROWS)
def test_url_advice_and_top_level_refusal_exact_lines(capsys, token, expected):
    """Both credentials on one URL mask once; prose, quotes and quiet advice stay exact."""
    assert url_advice(token) == expected
    assert main([token]) == EXIT_USAGE
    assert capsys.readouterr().err == f"crawlutron: {expected}\n"


@pytest.mark.parametrize("name", ["token", "api_key", "token%zz", "card_number%zz"])
def test_crawl_positional_argparse_error_masks_query_secret(capsys, name):
    """Kills mutant: SafeArgumentParser.error masking userinfo only leaks the query value."""
    assert main(["crawl", f"notaurl?{name}={CANARY}"]) == EXIT_USAGE
    assert capsys.readouterr().err == _crawl_error(
        f"argument url: {_refusal_line(f'notaurl?{name}=[REDACTED]')}"
    )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["https://ok.example/p?q=hello", f"https://h/p?token={CANARY}"],
            "unrecognized arguments: https://h/p?token=[REDACTED]",
        ),
        (
            ["https://ok.example/p?q=hello", f"--bogus=https://h/p?api_key={CANARY}"],
            "unrecognized arguments: --bogus=https://h/p?api_key=[REDACTED]",
        ),
        (
            ["https://ok.example/p?q=hello", "--max-pages", f"notanint?token%zz={CANARY}"],
            "argument --max-pages: invalid int value: 'notanint?token%zz=[REDACTED]'",
        ),
        (
            ["-o", f"https://h/p?token={CANARY}", "https://ok.example/p?q=hello"],
            "argument -o/--output: invalid choice: 'https://h/p?token=[REDACTED]' "
            "(choose from json, jsonl, ndjson, markdown, csv)",
        ),
    ],
)
def test_argparse_errors_mask_url_query_secrets(capsys, argv, message):
    """Every argparse refusal shape that echoes a URL-bearing token masks its query."""
    assert main(argv) == EXIT_USAGE
    assert capsys.readouterr().err == _crawl_error(message)


def test_base_url_refusal_masks_query_secret_while_quiet_base_stays(capsys):
    """The base-url preflight line is the same masked door for secret and quiet input."""
    assert main(["https://ok.example/p?q=hello", "--base-url", f"ftp://h/p?token={CANARY}"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        "invalid base URL 'ftp://h/p?token=[REDACTED]': scheme must be http or https "
        "(for example http://127.0.0.1:8765)\n"
    )
    assert main(["https://ok.example/p?q=hello", "--base-url", "ftp://h/p?q=hello"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        "invalid base URL 'ftp://h/p?q=hello': scheme must be http or https "
        "(for example http://127.0.0.1:8765)\n"
    )


def test_deployment_up_malformed_base_url_masks_query_secret(capsys):
    """The up door's malformed-URL refusal masks query secrets and keeps quiet text."""
    assert main(["up", "--no-docker", "--base-url", f"http://host:bad?token={CANARY}"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        "crawlutron up: malformed base URL 'http://host:bad?token=[REDACTED]': "
        "Port could not be cast to integer value as 'bad'; pass a URL like http://127.0.0.1:8765\n"
    )
    assert main(["up", "--no-docker", "--base-url", "http://host:bad?q=hello"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        "crawlutron up: malformed base URL 'http://host:bad?q=hello': "
        "Port could not be cast to integer value as 'bad'; pass a URL like http://127.0.0.1:8765\n"
    )
    spoofed = f"http://user:secret@host:bad?token%zz={CANARY}"
    assert main(["up", "--no-docker", "--base-url", spoofed]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        "crawlutron up: malformed base URL 'http://host:bad?token%zz=[REDACTED]': "
        "Port could not be cast to integer value as 'bad'; pass a URL like http://127.0.0.1:8765\n"
    )


def test_mcp_startup_refusal_exact_line_keeps_colon_separator(capsys, monkeypatch):
    """Kills mutant: URL redaction swallowing the colon before the refusal detail."""
    from crawlutron_mcp.transport import ServiceRefusal
    from crawlutron_mcp_app import __main__ as mcp_entry

    class _RefusingStartup:
        def __init__(self, endpoint):
            self.base_url = endpoint.base_url

        async def health(self):
            raise ServiceRefusal(self.base_url, "connection refused")

        async def aclose(self):
            return None

    monkeypatch.setattr(mcp_entry, "HttpServiceTransport", _RefusingStartup)
    assert mcp_entry.main(["--base-url", f"http://127.0.0.1:1?token%zz={CANARY}"]) == 3
    assert capsys.readouterr().err == (
        "crawlutron-mcp: crawlutron service unreachable at "
        "http://127.0.0.1:1?token%zz=[REDACTED]: connection refused\n"
    )
    assert mcp_entry.main(["--base-url", "http://127.0.0.1:1/?q=hello&page=2"]) == 3
    assert capsys.readouterr().err == (
        "crawlutron-mcp: crawlutron service unreachable at "
        "http://127.0.0.1:1/?q=hello&page=2: connection refused\n"
    )


def test_up_parser_error_masks_query_secret(capsys):
    """The core console parser's unrecognized-argument line is the same masked door."""
    with pytest.raises(SystemExit) as exit_code:
        main(["up", f"https://h/p?token={CANARY}"])
    assert exit_code.value.code == EXIT_USAGE
    assert capsys.readouterr().err == (
        f"{_UP_USAGE}crawlutron up: error: unrecognized arguments: https://h/p?token=[REDACTED]\n"
    )


def test_terminator_tail_in_refusal_and_usage_is_masked():
    """Kills mutant: a terminator char inside a secret value cannot leak its tail."""
    token = "notaurl?token=ab'cd"
    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert str(caught.value) == _refusal_line("notaurl?token=[REDACTED]")
    assert usage_error(token) == (
        f"crawlutron: unknown command 'notaurl?token=[REDACTED]'; valid commands: {VALID}"
    )


def test_code_and_zipcode_diagnostic_vocabulary_is_pinned(capsys):
    """Documented LOG over-mask: diagnostics mask both code and zipcode; data fields keep them."""
    assert main([f"notaurl?code={CANARY}"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        f"crawlutron: unknown command 'notaurl?code=[REDACTED]'; valid commands: {VALID}\n"
    )
    assert main(["notaurl?zipcode=90210"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        f"crawlutron: unknown command 'notaurl?zipcode=[REDACTED]'; valid commands: {VALID}\n"
    )


def test_quiet_crawl_url_and_usage_error_stay_byte_identical():
    """Quiet mutant kill: broadening the mask to every query value reds here."""
    token = "notaurl?q=hello"
    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert str(caught.value) == _refusal_line(token)
    assert usage_error(token) == f"crawlutron: unknown command '{token}'; valid commands: {VALID}"


def test_a_quiet_query_beside_a_secret_pair_stays_byte_identical():
    """Only the secret-named parameter's value changes; separators and quiet pairs stay."""
    token = f"notaurl?q=hello&page=2&token={CANARY}#frag"
    with pytest.raises(ValueError) as caught:
        crawl_url(token)
    assert str(caught.value) == _refusal_line("notaurl?q=hello&page=2&token=[REDACTED]#frag")


def test_fragment_secret_pair_is_masked_while_quiet_fragment_is_pinned():
    """Pinned fragment behavior: quiet fragment stays; a secret-named fragment pair masks."""
    with pytest.raises(ValueError) as caught:
        crawl_url("notaurl?q=hello&token=CANARY#session=CANARY2")
    assert str(caught.value) == _refusal_line("notaurl?q=hello&token=[REDACTED]#session=[REDACTED]")
    with pytest.raises(ValueError) as caught:
        crawl_url("http://host..com/x?q=hello#frag")
    assert str(caught.value) == ("not a crawl URL: 'http://host..com/x?q=hello#frag'; its host is not a name")


def test_quiet_top_level_and_refusal_lines_stay_byte_identical(capsys):
    """Exact quiet lines stay unchanged, with no marker and no rewritten query value."""
    assert main(["notaurl?q=hello"]) == EXIT_USAGE
    assert capsys.readouterr().err == (
        f"crawlutron: unknown command 'notaurl?q=hello'; valid commands: {VALID}\n"
    )
    assert main(["crawl", "notaurl?q=hello"]) == EXIT_USAGE
    assert capsys.readouterr().err == _crawl_error(f"argument url: {_refusal_line('notaurl?q=hello')}")


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["https://ok.example/p?q=hello", "https://h/p?q=hello"],
            "unrecognized arguments: https://h/p?q=hello",
        ),
        (
            ["https://ok.example/p?q=hello", "--max-pages", "nan?q=hello"],
            "argument --max-pages: invalid int value: 'nan?q=hello'",
        ),
    ],
)
def test_quiet_argparse_lines_stay_byte_identical(capsys, argv, message):
    """Quiet mutant kill: over-broad masking reds each argparse quiet line."""
    assert main(argv) == EXIT_USAGE
    assert capsys.readouterr().err == _crawl_error(message)


def test_quiet_up_parser_line_stays_byte_identical(capsys):
    """The up parser quiet row keeps its query value and exact line."""
    with pytest.raises(SystemExit):
        main(["up", "https://h/p?q=hello"])
    assert capsys.readouterr().err == (
        f"{_UP_USAGE}crawlutron up: error: unrecognized arguments: https://h/p?q=hello\n"
    )
