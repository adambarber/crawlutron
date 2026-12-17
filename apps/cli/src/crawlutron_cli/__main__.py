"""``crawlutron`` command line: thin HTTP client forwarding to the crawl service.

The CLI performs no SSRF, policy, or URL validation; it forwards URL and flags
to the service, which is the single source of truth.
"""

from __future__ import annotations

import argparse
import sys
import time

from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.console import SafeArgumentParser, masked_text, resolve_api_key, resolve_base_url
from crawlutron.deployment import DEFAULT_BASE_URL, run_up
from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron.safety.json_safe import ParseRefused, parse_stored_json
from crawlutron.service.error_rendering import mask_urls_for_display, redact_urls_in_text

from .body import ServiceBody
from .client import CrawlClient, CrawlClientError
from .contract import ContractMismatch
from .dispatch import crawl_url, looks_like_url, url_advice, usage_error
from .output import _BufferlessSinkError, write_bytes
from .preflight import async_door_payload, base_url_refusal, flag_refusal, unusable_accepted_report

__all__ = ["main"]

DEFAULT_POLL_INTERVAL = 1.0
_DEFAULT_HTTP_TIMEOUT = 300.0
DEFAULT_DEEP_CRAWL_BFS_DEPTH = 2

EXIT_SUCCESS = 0
EXIT_PARTIAL = 1
EXIT_USAGE = 2
EXIT_SERVER_OR_TRANSPORT = 3
EXIT_SIGINT = 130
EXIT_PROTOCOL = 4
#: The service body cannot be echoed: the sink has no byte buffer (stdout is text-only).
_EXIT_NO_BYTE_SINK = 5
#: An unexpected failure inside the CLI, kept apart from EXIT_PARTIAL (1), which means
#: the SERVICE reported partial results.
_EXIT_INTERNAL = 70

_OUTPUT_FORMATS = ("json", "jsonl", "ndjson", "markdown", "csv")
_DEEP_CRAWL_MODES = ("none", "bfs")
_EXIT_ON_MODES = ("none", "partial", "any")
_EXTRACTION_METHODS = tuple(member.value for member in CrawlExtractionMethod)


_HELP = (
    "usage: crawlutron <url> [options]\n"
    "       crawlutron crawl <url> [options]\n"
    "       crawlutron up --image IMAGE --tag TAG [--no-docker] [--build]\n"
    "       crawlutron service up --image IMAGE --tag TAG\n"
    "       crawlutron mcp [--base-url URL] [--api-key KEY]\n"
    "A bare first token that parses as a URL (scheme or host.tld shape) crawls;\n"
    "anything else is a usage error.\n"
    "exit codes: 0 success, 1 partial results, 2 bad flags or a request the\n"
    "       service rejected (4xx), 3 service refused or unreachable, 4 protocol,\n"
    "       5 stdout cannot\n"
    "       carry service bytes, 70 internal error, 130 interrupted\n"
)


def _report(payload: bytes) -> None:
    """Write one report line to stderr; a closed stream must not become a traceback."""
    try:
        write_bytes(sys.stderr, payload, diagnostic=True)
    except (OSError, ValueError):
        return


def _print_help() -> None:
    """Print compact usage and the exit-code table to stderr."""
    _report(_HELP.encode("utf-8"))


def _crawl_url_argument(token: str) -> str:
    """The crawl positional: one shape rule shared with top-level dispatch."""
    try:
        return crawl_url(token)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _crawl_args() -> argparse.ArgumentParser:
    parser = SafeArgumentParser(prog="crawlutron")
    parser.add_argument("url", type=_crawl_url_argument, help="URL to crawl (http(s)://host or host.tld).")
    _add_output_and_recursion_args(parser)
    _add_limit_args(parser)
    _add_strategy_extraction_args(parser)
    _add_async_webhook_args(parser)
    _add_delta_args(parser)
    _add_auth_trace_exit_args(parser)
    return parser


def _add_output_and_recursion_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-o", "--output", choices=_OUTPUT_FORMATS, default="json", help="Output format (default json)."
    )
    parser.add_argument(
        "--deep-crawl",
        choices=_DEEP_CRAWL_MODES,
        default="none",
        help="Recursion mode: none = single page, bfs = recursive (default none).",
    )


def _add_limit_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-pages", type=int, metavar="N", help="Total page cap (policy.limits.max_pages)."
    )
    parser.add_argument(
        "--max-depth", type=int, metavar="N", help="Recursion depth (policy.limits.max_depth)."
    )
    parser.add_argument(
        "--timeout",
        type=int,
        metavar="N",
        help="Per-strategy timeout seconds (policy.limits.timeout_seconds).",
    )
    parser.add_argument(
        "--max-retries", type=int, metavar="N", help="Retry count (policy.limits.max_retries)."
    )


def _add_strategy_extraction_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--strategy",
        action="append",
        metavar="STRATEGY",
        help="Fetch strategy; repeatable (policy.strategies).",
    )
    parser.add_argument(
        "--extraction", choices=_EXTRACTION_METHODS, help="Extraction method (policy.extraction)."
    )
    parser.add_argument(
        "--robots", action="store_true", default=None, help="Honor robots.txt (service default on)."
    )
    parser.add_argument(
        "--no-robots", action="store_false", dest="robots", default=None, help="Disable robots.txt."
    )


def _add_async_webhook_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--async", action="store_true", dest="async_mode", help="Accept 202 and return without waiting."
    )
    parser.add_argument("--wait", action="store_true", help="Submit async and poll until complete.")
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL,
        metavar="N",
        help="Seconds between status polls (default 1.0).",
    )
    parser.add_argument("--webhook", metavar="URL", help="Webhook delivery URL (async only).")


def _add_delta_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--changed-since",
        type=float,
        metavar="EPOCH",
        help="Epoch seconds; classify results against this time (delta crawl).",
    )
    parser.add_argument(
        "--baseline-request-id",
        metavar="ID",
        help="Prior request id to use as the delta baseline (caller-scoped).",
    )


def _add_auth_trace_exit_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--key", metavar="KEY", help="API key (env CRAWLUTRON_API_KEY).")
    parser.add_argument(
        "--base-url",
        metavar="URL",
        default=None,
        help=f"Service base URL (env CRAWLUTRON_BASE_URL, default {DEFAULT_BASE_URL}).",
    )
    parser.add_argument("--trace", action="store_true", help="Also print the crawl trace.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    parser.add_argument(
        "--exit-on",
        choices=_EXIT_ON_MODES,
        default="none",
        help="Exit 1 when: none=never, partial=success false, any=any result failed.",
    )


def _parse_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace | int:
    try:
        return parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code is None or code == 0:
            return EXIT_SUCCESS
        return EXIT_USAGE


def _build_payload(args: argparse.Namespace) -> dict[str, object]:
    """Map CLI flags 1:1 to wire fields; omit anything not explicitly given."""
    payload: dict[str, object] = {"url": args.url}
    policy: dict[str, object] = {}
    limits: dict[str, object] = {}

    if args.strategy:
        policy["strategies"] = list(args.strategy)
    if args.extraction:
        policy["extraction"] = args.extraction
    if args.timeout is not None:
        limits["timeout_seconds"] = args.timeout
    if args.max_retries is not None:
        limits["max_retries"] = args.max_retries
    if args.max_pages is not None:
        limits["max_pages"] = args.max_pages
    if args.max_depth is not None:
        limits["max_depth"] = args.max_depth
    if args.robots is not None:
        limits["respect_robots"] = args.robots
    if args.deep_crawl == "bfs" and args.max_depth is None:
        limits["max_depth"] = DEFAULT_DEEP_CRAWL_BFS_DEPTH
    if args.deep_crawl == "none" and args.max_depth is None:
        limits["max_depth"] = 0

    if limits:
        policy["limits"] = limits
    if policy or limits:
        payload["policy"] = policy
    if args.async_mode:
        payload["async_mode"] = True
    if args.webhook:
        payload["webhook_url"] = args.webhook
    if args.changed_since is not None:
        payload["changed_since"] = args.changed_since
    if args.baseline_request_id is not None:
        payload["baseline_request_id"] = args.baseline_request_id
    if args.output:
        payload["output_format"] = args.output
    return payload


def _handle_status(code: int, response: ServiceBody) -> int:
    """Convert a non-200 service response to an exit code, echoing its envelope.

    Verbatim per #1947, except a URL span, whose credential never reaches the terminal."""
    # surrogateescape round-trips invalid UTF-8; escaping off keeps every control byte.
    echoed = response.body.decode("utf-8", errors="surrogateescape")
    _report(mask_urls_for_display(masked_text(echoed)).encode("utf-8", errors="surrogateescape"))
    if 400 <= code < 500:
        return EXIT_USAGE
    return EXIT_SERVER_OR_TRANSPORT


def _redacted_text(message: str) -> str:
    """One line's text with URL spans and authority userinfo masked."""
    return redact_urls_in_text(masked_text(message))


def _error_message(message: str) -> bytes:
    """One stderr line's bytes for a client error, its URLs and userinfo redacted.

    The message can name the service URL, which is operator input, so a
    credential there must never reach the terminal.
    """
    return _redacted_text(message).encode("utf-8", errors="backslashreplace")


def _internal_error(exc: Exception) -> bytes:
    """One report line naming an unexpected failure, its URLs redacted, never a traceback.

    The smuggling door flattens newlines and masks credentials, so a payload or
    doorway echo in the text cannot forge a second line.
    """
    detail = _redacted_text(f"{type(exc).__name__}: {exc}")
    return f"crawlutron: internal error: {detail}".encode("utf-8", errors="backslashreplace")


def _report_bufferless_sink() -> int:
    """Report a text-only stdout as one line; a traceback would read as a crash."""
    _report(b"crawlutron: cannot write service bytes: stdout has no byte buffer")
    return _EXIT_NO_BYTE_SINK


def _parsed_body(body: bytes) -> object | None:
    """The body's parsed JSON, or None when it does not parse; one parse per body."""
    try:
        return parse_stored_json(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ParseRefused, ValueError):
        return None


def _exit_code_from_body(data: object | None, exit_on: str) -> int:
    """Decide whether a completed crawl is partial per --exit-on semantics."""
    if exit_on == "none":
        return EXIT_SUCCESS
    if not isinstance(data, dict):
        # A parsed non-dict body is an unknown outcome under strict modes.
        return EXIT_PROTOCOL
    if exit_on == "partial":
        return EXIT_SUCCESS if bool(data.get("success", True)) else EXIT_PARTIAL
    results = data.get("results")
    if results is None:
        return EXIT_SUCCESS
    if not isinstance(results, list):
        # A results field that is not a list is an unknown outcome, not a crash.
        return EXIT_PROTOCOL
    # exit_on == "any": any individual result carrying an error makes it partial.
    for result in results:
        if isinstance(result, dict) and result.get("error"):
            return EXIT_PARTIAL
    return EXIT_SUCCESS


def _request_id(data: object | None) -> str | None:
    """The request id a parsed body names, or None when it carries no usable one."""
    if not isinstance(data, dict):
        return None
    request_id = data.get("request_id")
    if not isinstance(request_id, (str, int)) or isinstance(request_id, bool):
        return None
    return str(request_id) or None


def _render_200(response: ServiceBody, args: argparse.Namespace) -> tuple[int, object | None] | None:
    """Render a 200 service body (write it, parse it once, decide its exit code) or None."""
    if response.status_code != 200:
        return None
    body = response.body
    write_bytes(sys.stdout, body, output=args.output, pretty=args.pretty)
    data = _parsed_body(body)
    return _exit_code_from_body(data, args.exit_on), data


def _trace_after_result(client: CrawlClient, request_id: str) -> int | None:
    """Print the trace for a completed result; return a refusal code or None."""
    trace_response = client.trace(request_id)
    if trace_response.status_code == 200:
        write_bytes(sys.stdout, b"\n")
        write_bytes(sys.stdout, trace_response.body)
        return None
    return _handle_status(trace_response.status_code, trace_response)


def _wait_and_print(client: CrawlClient, request_id: str, args: argparse.Namespace) -> int:
    """Poll the advertised retrieval door until terminal, then render and exit."""
    while True:
        response = client.result(request_id)
        rendered = _render_200(response, args)
        if rendered is not None:
            exit_code, data = rendered
            if args.trace:
                refusal = _trace_after_result(client, _request_id(data) or request_id)
                if refusal is not None:
                    return refusal
            return exit_code
        if response.status_code == 202:
            time.sleep(args.poll_interval)
            continue
        return _handle_status(response.status_code, response)


def _handle_sync(client: CrawlClient, response: ServiceBody, args: argparse.Namespace) -> int:
    rendered = _render_200(response, args)
    if rendered is None:
        return _handle_status(response.status_code, response)
    exit_code, data = rendered
    if args.trace:
        request_id = _request_id(data)
        if request_id:
            refusal = _trace_after_result(client, request_id)
            if refusal is not None:
                return refusal
    return exit_code


def run_crawl(
    argv: list[str],
    client: CrawlClient | None = None,
) -> int:
    """Run the crawl command; ``client`` is injected for tests (MockTransport)."""
    parser = _crawl_args()
    parsed = _parse_args(parser, argv)
    if isinstance(parsed, int):
        return parsed
    args = parsed

    refusal = flag_refusal(args)
    if refusal is not None:
        _report(f"crawlutron: {refusal}".encode("utf-8", errors="backslashreplace"))
        return EXIT_USAGE
    api_key = resolve_api_key(args.key)
    base_url = resolve_base_url(DEFAULT_BASE_URL, args.base_url)
    base_refusal = base_url_refusal(base_url)
    if base_refusal is not None:
        _report(_error_message(base_refusal))
        return EXIT_USAGE
    payload = _build_payload(args)

    owned: CrawlClient | None = None
    try:
        if client is None:
            owned = CrawlClient(base_url=base_url, api_key=api_key, timeout=_DEFAULT_HTTP_TIMEOUT)
            client = owned
        payload = async_door_payload(args, payload)
        response = client.crawl(payload)
        if args.wait and response.status_code == 202:
            body = response.body
            write_bytes(sys.stdout, body)
            request_id = _request_id(_parsed_body(body))
            if request_id is None:
                _report(unusable_accepted_report(body))
                return EXIT_PROTOCOL
            return _wait_and_print(client, request_id, args)
        if (args.async_mode or args.webhook) and response.status_code == 202:
            write_bytes(sys.stdout, response.body)
            return EXIT_SUCCESS
        return _handle_sync(client, response, args)
    except _BufferlessSinkError:
        return _report_bufferless_sink()
    except ContractMismatch as exc:
        _report(_error_message(f"service contract mismatch: {exc}"))
        return EXIT_PROTOCOL
    except CrawlClientError as exc:
        _report(_error_message(str(exc)))
        return EXIT_SERVER_OR_TRANSPORT
    except KeyboardInterrupt:
        return EXIT_SIGINT
    except Exception as exc:
        # The boundary reports one redacted line: an uncaught crash must never
        # borrow EXIT_PARTIAL, which means the service reported partial results.
        _report(_internal_error(exc))
        return _EXIT_INTERNAL
    finally:
        if owned is not None:
            owned.close()


def _up(argv: list[str]) -> int:
    """The up door: an interrupt is the documented 130, never a traceback."""
    try:
        return run_up(argv)
    except KeyboardInterrupt:
        return EXIT_SIGINT


def run_mcp(argv: list[str]) -> int:
    """The mcp door: hand the remaining args to the MCP app's stdio entry point."""
    import crawlutron_mcp_app.__main__ as mcp_entry

    return mcp_entry.main(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point: parse argv and dispatch to a subcommand or the crawl door.

    Dispatch rule (apps/cli dispatch.py): known subcommands win; a bare token is
    a crawl URL only when it parses as one; anything else is a usage error.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    warn_unknown_env_names()
    if not argv:
        _print_help()
        return EXIT_USAGE
    head, rest = argv[0], argv[1:]
    if head == "service":
        if not rest or rest[0] != "up":
            _print_help()
            return EXIT_USAGE
        return _up(rest[1:])
    if head == "up":
        return _up(rest)
    if head == "mcp":
        return run_mcp(rest)
    if head == "crawl":
        return run_crawl(rest)
    if head.startswith("-") or looks_like_url(head):
        # Flags belong to the crawl parser (--help, --exit-on, ...); a bare
        # token that parses as a URL is the documented convenience form.
        return run_crawl(argv)
    advice = url_advice(head)
    if advice is not None:
        _report(f"crawlutron: {advice}".encode())
        return EXIT_USAGE
    _report(usage_error(head).encode("utf-8"))
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
