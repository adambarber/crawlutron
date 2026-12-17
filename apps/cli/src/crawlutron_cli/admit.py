"""``crawlutron admit``: ask the service's admission door before a crawl.

The CLI forwards the raw URL string and prints the service's verdict; it runs no
admission, policy, or URL validation of its own.
"""

from __future__ import annotations

import argparse
import sys

from crawlutron.console import SafeArgumentParser

from .client import CrawlClient, CrawlClientError
from .contract import ContractMismatch
from .exits import (
    _EXIT_INTERNAL,
    EXIT_PROTOCOL,
    EXIT_SUCCESS,
    EXIT_USAGE,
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
from .preflight import add_auth_args, opened_client, resolve_target

__all__ = ["run_admit"]


def _admit_parser() -> argparse.ArgumentParser:
    """The admit parser: a plain-string URL, so the service judges every shape."""
    parser = SafeArgumentParser(prog="crawlutron")
    parser.add_argument("url", help="Raw URL to admit or refuse; sent verbatim to the service.")
    parser.add_argument(
        "--check-robots",
        action="store_true",
        help="Also run the robots.txt check (the one I/O arm; off by default).",
    )
    add_auth_args(parser)
    return parser


def _parse_url_args(argv: list[str]) -> argparse.Namespace | int:
    """Parse admit argv; --help exits 0 and a usage refusal reports EXIT_USAGE."""
    try:
        return _admit_parser().parse_args(argv)
    except SystemExit as error:
        return EXIT_SUCCESS if error.code in (None, 0) else EXIT_USAGE


def _admit_payload(args: argparse.Namespace) -> dict[str, object]:
    """Map admit flags 1:1 to the request fields; omit anything not explicitly given."""
    payload: dict[str, object] = {"url": args.url}
    if args.check_robots:
        payload["check_robots"] = True
    return payload


def _is_check_state(value: object) -> bool:
    """True for one server tri-state: pass, not_run, or refused:<lower_snake>."""
    if not isinstance(value, str):
        return False
    if value in ("pass", "not_run"):
        return True
    if not value.startswith("refused:"):
        return False
    reason = value[len("refused:") :]
    return bool(reason) and all(char == "_" or "a" <= char <= "z" for char in reason)


def _is_admit_verdict(data: object) -> bool:
    """True only for a JSON admit verdict: a bool admitted, a checks map, string optionals.

    An older service omits ``check_states``; absence is tolerated and pinned by a row,
    but when the field is present its values must match the server's closed tri-state.
    """
    if not isinstance(data, dict) or not isinstance(data.get("admitted"), bool):
        return False
    checks = data.get("checks")
    if not isinstance(checks, dict):
        return False
    if not all(value is None or isinstance(value, str) for value in checks.values()):
        return False
    if "check_states" in data:
        states = data["check_states"]
        if not isinstance(states, dict):
            return False
        if not all(_is_check_state(value) for value in states.values()):
            return False
    optional_strings = (data.get("classification"), data.get("canonical_url"))
    return all(value is None or isinstance(value, str) for value in optional_strings)


def run_admit(argv: list[str], client: CrawlClient | None = None) -> int:
    """Run the admit command; ``client`` is injected for tests (MockTransport)."""
    parsed = _parse_url_args(argv)
    if isinstance(parsed, int):
        return parsed
    args = parsed
    target = resolve_target(args)
    if isinstance(target, int):
        return target
    api_key, base_url = target
    payload = _admit_payload(args)
    try:
        with opened_client(client, base_url=base_url, api_key=api_key, factory=CrawlClient) as active:
            response = active.admit(payload)
            if response.status_code != 200:
                return echo_status(response.status_code, response.body)
            if not _is_admit_verdict(parse_body(response.body)):
                report_line(
                    b"crawlutron: malformed admit response: expected a JSON verdict with admitted and checks"
                )
                return EXIT_PROTOCOL
            write_bytes(sys.stdout, response.body)
            return EXIT_SUCCESS
    except _BufferlessSinkError:
        return report_bufferless_sink()
    except (ContractMismatch, CrawlClientError, KeyboardInterrupt) as exc:
        return client_failure_exit(exc)
    except Exception as exc:
        report_line(redacted_line(f"crawlutron: internal error: {type(exc).__name__}: {exc}"))
        return _EXIT_INTERNAL
