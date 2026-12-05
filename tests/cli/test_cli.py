"""CLI behavior: exit codes, output modes, async/wait, error passthrough, Docker lifecycle.

All service calls are hermetic: httpx.MockTransport stands in for the crawl service, and subprocess is
scripted for ``crawl up``. No real Docker daemon, no network, no SSRF/policy imports in the CLI package.
"""

from __future__ import annotations

import ast
import io
import json
import os
import sys
from pathlib import Path

import httpx

from crawlutron_cli.__main__ import (
    DEFAULT_DEEP_CRAWL_BFS_DEPTH,
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SIGINT,
    EXIT_SUCCESS,
    EXIT_USAGE,
    run_crawl,
)
from crawlutron_cli.client import CrawlClient
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

SERVICE_BASE = "http://service.example"
DEFAULT_URL = "http://127.0.0.1/page"


def _transport(handler):
    return httpx.MockTransport(handler)


def _json_handler(status_code: int, payload: object, capture: list[httpx.Request] | None = None):
    """Return a MockTransport handler that answers ``status_code`` with ``payload``."""

    def handle(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture.append(request)
        body = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload
        return httpx.Response(status_code, content=body, headers={"content-type": "application/json"})

    return handle


def _failing_handler(exc: BaseException):
    def handle(request: httpx.Request) -> httpx.Response:
        raise exc

    return handle


def _default_transport(capture: list[httpx.Request]):
    """The default successful crawl service: 200 with a minimal result envelope."""
    return _transport(_json_handler(200, {"request_id": "r1", "success": True, "results": []}, capture))


def _success_response() -> httpx.Response:
    """A terminal successful crawl result as an httpx response."""
    return httpx.Response(
        200,
        content=json.dumps({"request_id": "r1", "success": True, "results": []}).encode(),
        headers={"content-type": "application/json"},
    )


GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "golden"


def _golden_body(name: str) -> bytes:
    return (GOLDEN_DIR / name).read_bytes()


def _crawl_client(transport, api_key: str | None = None) -> CrawlClient:
    http_client = httpx.Client(transport=transport)
    return CrawlClient(base_url=SERVICE_BASE, api_key=api_key, timeout=300.0, client=http_client)


def _run(capture: list[httpx.Request], argv: list[str], api_key: str | None = None, transport=None):
    if transport is None:
        transport = _default_transport(capture)
    with _crawl_client(transport, api_key) as client:
        return run_crawl(argv, client=client)


def test_cli_package_has_no_admission_policy_or_ssrf_imports():
    """Contract pin: the CLI package imports no admission/SSRF/policy validation internals."""
    import crawlutron_cli

    package = os.path.dirname(crawlutron_cli.__file__)
    forbidden = (
        "crawlutron.admission",
        "safe_url.host_policy",
        "safe_url.normalized_url",
        "crawlutron.safety",
        "validate_wire_policy",
    )
    for root, _dirs, files in os.walk(package):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(root, name)
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    assert node.module is None or not any(
                        node.module.startswith(forbidden_mod) for forbidden_mod in forbidden
                    ), f"{path} imports {node.module}"
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not any(alias.name.startswith(forbidden_mod) for forbidden_mod in forbidden), (
                            f"{path} imports {alias.name}"
                        )


def test_cli_imports_no_crawlutron_mcp_symbol():
    """The CLI must not depend on the MCP package.

    Service bring-up (deployment.py) now lives in crawlutron.core, so the
    CLI's __main__ sources no crawlutron_mcp symbol at module scope.
    """
    sources = discovered_files(REPO_ROOT, "apps/cli/src/crawlutron_cli/__main__.py", include_content=True)
    assert len(sources) == 1, f"expected exactly one cli __main__, found {sorted(sources)}"
    (path, text) = next(iter(sources.items()))
    assert "crawlutron_mcp" not in text, f"{path} still references crawlutron_mcp"


def test_exit_code_200_returns_zero_and_prints_body(capsys):
    capture: list[httpx.Request] = []
    code = _run(capture, [DEFAULT_URL])
    assert code == EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "r1" in out
    assert capture[0].url == f"{SERVICE_BASE}/v1/crawl"
    assert json.loads(capture[0].content or b"{}")["url"] == DEFAULT_URL


def test_exit_code_422_returns_two_and_surfaces_envelope(capsys):
    envelope = {"code": "validation_error", "message": "Request validation failed", "details": {}}
    transport = _transport(_json_handler(422, envelope))
    code = _run([], [DEFAULT_URL, "--output", "csv"], transport=transport)
    assert code == EXIT_USAGE
    err = capsys.readouterr().err
    assert "validation_error" in err


def test_exit_code_401_returns_two(capsys):
    envelope = {"code": "unauthenticated", "message": "Invalid API key", "details": {}}
    transport = _transport(_json_handler(401, envelope))
    code = _run([], [DEFAULT_URL], transport=transport)
    assert code == EXIT_USAGE
    err = capsys.readouterr().err
    assert "unauthenticated" in err, "a 401 must be distinguishable from an argv error"


def test_exit_code_500_returns_three(capsys):
    transport = _transport(_json_handler(500, {"code": "internal_error", "message": "boom", "details": {}}))
    code = _run([], [DEFAULT_URL], transport=transport)
    assert code == EXIT_SERVER_OR_TRANSPORT


def test_exit_code_connect_error_returns_three(capsys):
    request = httpx.Request("POST", f"{SERVICE_BASE}/v1/crawl")
    transport = _transport(_failing_handler(httpx.ConnectError("refused", request=request)))
    code = _run([], [DEFAULT_URL], transport=transport)
    assert code == EXIT_SERVER_OR_TRANSPORT


def test_exit_code_timeout_returns_three(capsys):
    request = httpx.Request("POST", f"{SERVICE_BASE}/v1/crawl")
    transport = _transport(_failing_handler(httpx.ReadTimeout("timed out", request=request)))
    code = _run([], [DEFAULT_URL], transport=transport)
    assert code == EXIT_SERVER_OR_TRANSPORT


def test_exit_code_keyboard_interrupt_returns_130(capsys):
    transport = _transport(_failing_handler(KeyboardInterrupt()))
    code = _run([], [DEFAULT_URL], transport=transport)
    assert code == EXIT_SIGINT


def test_output_mode_markdown_prints_body_byte_for_byte(capsys):
    body = b"---\nmarkdown content\n"
    transport = _transport(
        lambda request: httpx.Response(
            200, content=body, headers={"content-type": "text/markdown; charset=utf-8"}
        )
    )
    code = _run([], [DEFAULT_URL, "--output", "markdown"], transport=transport)
    assert code == EXIT_SUCCESS
    assert capsys.readouterr().out == "---\nmarkdown content\n"


def test_output_mode_csv_prints_body_byte_for_byte(capsys):
    body = b"original_url,status\nhttp://127.0.0.1/page,ok\n"
    transport = _transport(
        lambda request: httpx.Response(200, content=body, headers={"content-type": "text/csv; charset=utf-8"})
    )
    code = _run([], [DEFAULT_URL, "--output", "csv"], transport=transport)
    assert code == EXIT_SUCCESS
    assert capsys.readouterr().out == "original_url,status\nhttp://127.0.0.1/page,ok\n"


def test_golden_body_printed_byte_for_byte(capsys):
    """The CLI echoes the service body faithfully; golden body lives under
    tests/cli/fixtures/golden/ (referenced by the issue brief)."""
    golden = _golden_body("crawl_success.json")
    transport = _transport(
        lambda request: httpx.Response(200, content=golden, headers={"content-type": "application/json"})
    )
    code = _run([], [DEFAULT_URL], transport=transport)
    assert code == EXIT_SUCCESS
    assert capsys.readouterr().out == golden.decode("utf-8")


def _inject_mock_transport(monkeypatch, transport: httpx.MockTransport) -> None:
    """Patch httpx.Client (as imported by CrawlClient) so run_crawl's
    client=None path constructs a CrawlClient that sends through ``transport``."""
    import crawlutron_cli.client as client_module

    real = client_module.httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = transport
        return real(*args, **kwargs)

    monkeypatch.setattr(client_module.httpx, "Client", patched)


def _capture_response(request: httpx.Request, capture: list[httpx.Request]) -> httpx.Response:
    capture.append(request)
    return httpx.Response(200, content=b"{}", headers={"content-type": "application/json"})


def test_api_key_sent_as_x_api_key_header(monkeypatch):
    """The --key flag is the only header source: run_crawl reads it and the
    constructed client sends X-API-Key; nothing is preset on the client."""
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL, "--key", "secret-key"], client=None)
    assert code == EXIT_SUCCESS
    assert capture[0].headers.get("x-api-key") == "secret-key"


def test_api_key_from_env(monkeypatch):
    """CRAWLUTRON_API_KEY is the only header source: run_crawl reads it from the
    env and the constructed client sends X-API-Key; nothing is preset."""
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "env-key")
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL], client=None)
    assert code == EXIT_SUCCESS
    assert capture[0].headers.get("x-api-key") == "env-key"


def test_api_key_empty_sends_no_header(monkeypatch):
    """--key "" sends no X-API-Key header: the empty key is falsy, so the
    request proceeds unauthenticated and the service answers 401."""
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "")
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL, "--key", ""], client=None)
    assert code == EXIT_SUCCESS
    assert "x-api-key" not in capture[0].headers


def test_api_key_whitespace_is_unset(monkeypatch):
    """--key " " is unset: it falls back to the env key, never an empty header."""
    monkeypatch.delenv("CRAWLUTRON_API_KEY", raising=False)
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL, "--key", " "], client=None)
    assert code == EXIT_SUCCESS
    assert "x-api-key" not in capture[0].headers
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "env-key")
    assert run_crawl([DEFAULT_URL, "--key", " "], client=None) == EXIT_SUCCESS
    assert capture[-1].headers.get("x-api-key") == "env-key"


def test_flags_map_to_wire_fields(capsys):
    capture: list[httpx.Request] = []
    transport = _default_transport(capture)
    with _crawl_client(transport) as client:
        code = run_crawl(
            [
                DEFAULT_URL,
                "--timeout",
                "10",
                "--max-retries",
                "3",
                "--max-pages",
                "25",
                "--max-depth",
                "2",
                "--strategy",
                "HTTP_DECLARED_CRAWLER",
                "--extraction",
                "document",
                "--no-robots",
                "--deep-crawl",
                "bfs",
            ],
            client=client,
        )
    assert code == EXIT_SUCCESS
    sent = json.loads(capture[0].content or b"{}")
    policy = sent["policy"]
    assert policy["strategies"] == ["HTTP_DECLARED_CRAWLER"]
    assert policy["extraction"] == "document"
    limits = policy["limits"]
    assert limits["timeout_seconds"] == 10
    assert limits["max_retries"] == 3
    assert limits["max_pages"] == 25
    assert limits["max_depth"] == 2
    assert limits["respect_robots"] is False


def test_limits_only_flags_reach_policy_without_strategy(capsys):
    """--max-pages/--timeout/--max-retries/--no-robots reach policy.limits with no --strategy."""
    captured: list[httpx.Request] = []
    assert (
        _run(
            captured,
            [DEFAULT_URL, "--max-pages", "50", "--timeout", "60", "--max-retries", "7", "--no-robots"],
        )
        == EXIT_SUCCESS
    )
    body = json.loads(captured[0].content or b"{}")
    policy = body["policy"]
    assert "strategies" not in policy
    assert "extraction" not in policy
    limits = policy["limits"]
    assert limits["timeout_seconds"] == 60
    assert limits["max_retries"] == 7
    assert limits["max_pages"] == 50
    assert limits["respect_robots"] is False


def test_async_returns_202_envelope_and_exits_zero(capsys):
    capture: list[httpx.Request] = []
    envelope = {"status": "accepted", "request_id": "r1", "status_url": "/v1/crawl/r1", "webhook_url": None}
    transport = _transport(_json_handler(202, envelope, capture))
    with _crawl_client(transport) as client:
        code = run_crawl([DEFAULT_URL, "--async"], client=client)
    assert code == EXIT_SUCCESS
    assert capture[0].url == f"{SERVICE_BASE}/v1/crawl"
    assert json.loads(capture[0].content or b"{}")["async_mode"] is True
    out = capsys.readouterr().out
    assert "r1" in out


def test_wait_polls_until_terminal_and_returns_result(capsys):
    state = {"first": True}

    def handle(request: httpx.Request) -> httpx.Response:
        if state["first"]:
            state["first"] = False
            return httpx.Response(
                202,
                content=json.dumps(
                    {
                        "status": "accepted",
                        "request_id": "r1",
                        "status_url": "/v1/crawl/r1",
                        "webhook_url": None,
                    }
                ).encode(),
                headers={"content-type": "application/json"},
            )
        return _success_response()

    transport = _transport(handle)
    with _crawl_client(transport) as client:
        code = run_crawl([DEFAULT_URL, "--wait"], client=client)
    assert code == EXIT_SUCCESS


def test_trace_prints_trace_after_crawl(capsys):
    trace_capture: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if "/trace" in request.url.path:
            trace_capture.append(request)
        return _success_response()

    transport = _transport(handle)
    with _crawl_client(transport) as client:
        code = run_crawl([DEFAULT_URL, "--trace"], client=client)
    assert code == EXIT_SUCCESS
    assert trace_capture


class _RecordingTextSink(io.TextIOWrapper):
    """A text stream that records every write which goes through the locale encoder."""

    def __init__(self, raw: io.BytesIO) -> None:
        super().__init__(raw, encoding="utf-8", newline=None)
        self.text_writes: list[str] = []

    def write(self, text: str) -> int:
        """Record the text, then write it, so a text-path write cannot hide."""
        self.text_writes.append(text)
        return super().write(text)


def test_the_trace_separator_is_a_buffer_write_that_precedes_the_body(monkeypatch):
    """The blank-line separator precedes the trace body as bytes, never via the text encoder."""
    crawl_body = b'{"request_id":"r1","success":true,"results":[]}'
    trace_body = b'{"strategies":[{"name":"x"}]}'

    def handle(request: httpx.Request) -> httpx.Response:
        body = trace_body if "/trace" in request.url.path else crawl_body
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    raw = io.BytesIO()
    sink = _RecordingTextSink(raw)
    monkeypatch.setattr(sys, "stdout", sink)
    try:
        with _crawl_client(_transport(handle)) as client:
            code = run_crawl([DEFAULT_URL, "--trace"], client=client)
        sys.stdout.flush()
        written = raw.getvalue()
    finally:
        sink.detach()
    assert code == EXIT_SUCCESS
    assert written == crawl_body + b"\n" + b"\n" + trace_body + b"\n"
    assert sink.text_writes == [], "the separator went through the locale encoder, not the byte buffer"


def test_main_with_no_args_returns_usage():
    from crawlutron_cli.__main__ import main

    assert main([]) == EXIT_USAGE


def test_main_help_returns_zero():
    from crawlutron_cli.__main__ import main

    assert main(["--help"]) == EXIT_SUCCESS


def _sent_limits(argv: list[str]) -> dict[str, object]:
    """The policy.limits map for a CLI invocation, via the real crawl request."""
    captured: list[httpx.Request] = []
    assert _run(captured, argv) == EXIT_SUCCESS
    body = json.loads(captured[0].content or b"{}")
    policy = body["policy"]
    assert isinstance(policy, dict)
    limits = policy.get("limits")
    assert isinstance(limits, dict)
    return limits


def test_explicit_max_depth_survives_default_deep_crawl():
    """--max-depth 2 with deep-crawl absent (defaults none) reaches limits.max_depth."""
    assert _sent_limits([DEFAULT_URL, "--max-depth", "2"])["max_depth"] == 2


def test_no_max_depth_defaults_to_zero_for_single_page():
    """Absent --max-depth with deep-crawl none maps max_depth to 0."""
    assert _sent_limits([DEFAULT_URL])["max_depth"] == 0


def test_bfs_without_max_depth_uses_bfs_default():
    """--deep-crawl bfs with absent --max-depth maps to the bfs depth default."""
    assert _sent_limits([DEFAULT_URL, "--deep-crawl", "bfs"])["max_depth"] == DEFAULT_DEEP_CRAWL_BFS_DEPTH


def test_explicit_max_depth_wins_over_bfs_default():
    """Explicit --max-depth overrides the bfs-default depth."""
    assert _sent_limits([DEFAULT_URL, "--deep-crawl", "bfs", "--max-depth", "2"])["max_depth"] == 2
