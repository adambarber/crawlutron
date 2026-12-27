"""``crawlutron`` command line: thin HTTP client forwarding to the crawl service.

The CLI performs no SSRF, policy, or URL validation; it forwards URL and flags
to the service, which is the single source of truth.
"""

from __future__ import annotations

import argparse
import sys
import time

from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.policy_file import PolicyFile, PolicyFileRefusal, load_policy_file
from crawlutron.config.policy_path import PolicyPathRefusal, resolve_policy_path
from crawlutron.console import SafeArgumentParser
from crawlutron.deployment import run_up
from crawlutron.deployment_audit import audit_report
from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron.safety.json_safe import dump_json

from .admit import run_admit
from .body import ServiceBody
from .client import CrawlClient, CrawlClientError
from .contract import ContractMismatch
from .dispatch import crawl_url, looks_like_url, url_advice, usage_error
from .exits import (
    _EXIT_INTERNAL,
    EXIT_PARTIAL,
    EXIT_PROTOCOL,
    EXIT_SIGINT,
    EXIT_SUCCESS,
    EXIT_USAGE,
)
from .exits import (
    EXIT_SERVER_OR_TRANSPORT as EXIT_SERVER_OR_TRANSPORT,
)
from .output import (
    _BufferlessSinkError,
    client_failure_exit,
    echo_status,
    parse_body,
    redacted_line,
    report_bufferless_sink,
    report_line,
    write_bytes,
)
from .preflight import (
    add_auth_args,
    async_door_payload,
    flag_refusal,
    opened_client,
    resolve_target,
    unusable_accepted_report,
)

__all__ = ["main"]

DEFAULT_POLL_INTERVAL = 1.0
DEFAULT_DEEP_CRAWL_BFS_DEPTH = 2

#: Deployment audit verdict FAIL: the resolved configuration is not compliant.
_EXIT_AUDIT_FAILED = 6

_OUTPUT_FORMATS = ("json", "jsonl", "ndjson", "markdown", "csv")
_DEEP_CRAWL_MODES = ("none", "bfs")
_EXIT_ON_MODES = ("none", "partial", "any")
_EXTRACTION_METHODS = tuple(member.value for member in CrawlExtractionMethod)


_HELP = (
    "usage: crawlutron <url> [options]\n"
    "       crawlutron crawl <url> [options]\n"
    "       crawlutron admit <url> [--check-robots] [--key KEY] [--base-url URL]\n"
    "       crawlutron up --image IMAGE --tag TAG [--no-docker] [--build]\n"
    "       crawlutron service up --image IMAGE --tag TAG\n"
    "       crawlutron mcp [--base-url URL] [--api-key KEY]\n"
    "       crawlutron audit --json\n"
    "A bare first token that parses as a URL (scheme or host.tld shape) crawls;\n"
    "anything else is a usage error.\n"
    "exit codes: 0 success, 1 partial results, 2 bad flags or a request the\n"
    "       service rejected (4xx), 3 service refused or unreachable, 4 protocol,\n"
    "       5 stdout cannot\n"
    "       carry service bytes, 6 audit configuration FAIL, 70 internal error,\n"
    "       130 interrupted\n"
)


def _print_help() -> None:
    """Print compact usage and the exit-code table to stderr."""
    report_line(_HELP.encode("utf-8"))


def _crawl_url_argument(token: str) -> str:
    """The crawl positional: one shape rule shared with top-level dispatch."""
    try:
        return crawl_url(token)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _crawl_args() -> argparse.ArgumentParser:
    parser = SafeArgumentParser(prog="crawlutron")
    parser.add_argument("url", type=_crawl_url_argument, help="URL to crawl (http(s)://host or host.tld).")
    parser.add_argument(
        "--policy",
        metavar="PATH",
        help="TOML policy file to assert against the server's loaded policy sha256.",
    )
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
    add_auth_args(parser)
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
    """Convert a non-200 service response to an exit code, echoing its envelope."""
    return echo_status(code, response.body)


def _internal_error(exc: Exception) -> bytes:
    """One report line naming an unexpected failure, its URLs redacted, never a traceback."""
    return redacted_line(f"crawlutron: internal error: {type(exc).__name__}: {exc}")


def _parsed_body(body: bytes) -> object | None:
    """The body's parsed JSON, or None when it does not parse; one parse per body."""
    return parse_body(body)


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


def _policy_from_args(args: argparse.Namespace) -> tuple[PolicyFile | None, int | None]:
    """Resolve and load ``--policy``; report a shared path or loader refusal and return usage."""
    try:
        policy_path = resolve_policy_path(args.policy)
    except PolicyPathRefusal as path_refusal:
        report_line(redacted_line(f"crawlutron: invalid --policy: {path_refusal.detail}"))
        return None, EXIT_USAGE
    if policy_path is None:
        return None, None
    try:
        return load_policy_file(policy_path), None
    except PolicyFileRefusal as policy_refusal:
        report_line(redacted_line(f"crawlutron: {policy_refusal}"))
        return None, EXIT_USAGE


def run_crawl(
    argv: list[str],
    client: CrawlClient | None = None,
) -> int:
    """Run the crawl command; ``client`` is injected for tests (MockTransport)."""
    parsed = _parse_args(_crawl_args(), argv)
    if isinstance(parsed, int):
        return parsed
    args = parsed
    refusal = flag_refusal(args)
    if refusal is not None:
        report_line(redacted_line(f"crawlutron: {refusal}"))
        return EXIT_USAGE
    policy_file, refusal_code = _policy_from_args(args)
    if refusal_code is not None:
        return refusal_code
    target = resolve_target(args)
    if isinstance(target, int):
        return target
    api_key, base_url = target
    payload = _build_payload(args)
    try:
        with opened_client(client, base_url=base_url, api_key=api_key, factory=CrawlClient) as active:
            if policy_file is not None:
                mismatch = active.prove_contract().policy_file_refusal(policy_file)
                if mismatch is not None:
                    report_line(redacted_line(f"crawlutron: {mismatch}"))
                    return EXIT_PROTOCOL
            payload = async_door_payload(args, payload)
            response = active.crawl(payload)
            if args.wait and response.status_code == 202:
                body = response.body
                write_bytes(sys.stdout, body)
                request_id = _request_id(_parsed_body(body))
                if request_id is None:
                    report_line(unusable_accepted_report(body))
                    return EXIT_PROTOCOL
                return _wait_and_print(active, request_id, args)
            if (args.async_mode or args.webhook) and response.status_code == 202:
                write_bytes(sys.stdout, response.body)
                return EXIT_SUCCESS
            return _handle_sync(active, response, args)
    except _BufferlessSinkError:
        return report_bufferless_sink()
    except (ContractMismatch, CrawlClientError, KeyboardInterrupt) as exc:
        return client_failure_exit(exc)
    except Exception as exc:
        # The boundary reports one redacted line: an uncaught crash must never
        # borrow EXIT_PARTIAL, which means the service reported partial results.
        report_line(_internal_error(exc))
        return _EXIT_INTERNAL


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
    if head == "admit":
        return run_admit(rest)
    if head == "crawl":
        return run_crawl(rest)
    if head == "audit":
        try:
            if rest != ["--json"]:
                _print_help()
                return EXIT_USAGE
            report = audit_report()
            write_bytes(sys.stdout, dump_json(report).encode("utf-8"))
        except _BufferlessSinkError:
            return report_bufferless_sink()
        except KeyboardInterrupt:
            return EXIT_SIGINT
        except Exception as exc:
            report_line(_internal_error(exc))
            return _EXIT_INTERNAL
        return EXIT_SUCCESS if report["verdict"] == "PASS" else _EXIT_AUDIT_FAILED
    if head.startswith("-") or looks_like_url(head):
        # Flags belong to the crawl parser (--help, --exit-on, ...); a bare
        # token that parses as a URL is the documented convenience form.
        return run_crawl(argv)
    advice = url_advice(head)
    if advice is not None:
        report_line(redacted_line(f"crawlutron: {advice}"))
        return EXIT_USAGE
    report_line(redacted_line(usage_error(head)))
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
