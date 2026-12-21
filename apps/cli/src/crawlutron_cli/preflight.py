"""Local usage-door checks and request preparation before dialing the crawl service."""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable, Generator
from contextlib import contextmanager

import httpx

from crawlutron.console import masked_text, resolve_api_key, resolve_base_url
from crawlutron.deployment import DEFAULT_BASE_URL
from crawlutron.service.error_rendering import mask_urls_for_display

from .client import CrawlClient
from .exits import EXIT_USAGE
from .output import redacted_line, report_line

__all__ = [
    "add_auth_args",
    "async_door_payload",
    "base_url_refusal",
    "flag_refusal",
    "opened_client",
    "resolve_target",
    "unusable_accepted_report",
]

_BASE_URL_SCHEMES = ("http", "https")
_BASE_URL_EXAMPLE = "http://127.0.0.1:8765"
_DEFAULT_HTTP_TIMEOUT = 300.0


def _is_utf8(text: str) -> bool:
    """True when ``text`` is valid UTF-8 text, not surrogate-escaped argv bytes."""
    try:
        text.encode("utf-8")
    except UnicodeError:
        return False
    return True


def flag_refusal(args: argparse.Namespace) -> str | None:
    """A one-line refusal for a crawl flag combination or value the CLI cannot honour."""
    if args.trace and not args.wait and (args.async_mode or args.webhook is not None):
        return (
            "invalid flag combination --trace with --async or --webhook alone: "
            "--trace needs a crawl result; drop --async/--webhook or add --wait"
        )
    if not math.isfinite(args.poll_interval) or args.poll_interval <= 0:
        return (
            f"invalid --poll-interval {args.poll_interval!r}: expected a finite positive "
            "number of seconds (for example --poll-interval 0.5)"
        )
    if args.changed_since is not None and not math.isfinite(args.changed_since):
        return (
            f"invalid --changed-since {args.changed_since!r}: expected a finite epoch time "
            "in seconds (for example --changed-since 1700000000)"
        )
    if args.webhook is not None and not _is_utf8(args.webhook):
        return (
            "invalid --webhook: expected valid UTF-8 URL text "
            "(for example --webhook https://example.com/hook); omit it for no delivery"
        )
    if args.webhook is not None and not args.webhook.strip():
        return (
            "invalid --webhook: expected a non-empty URL "
            "(for example --webhook https://example.com/hook); omit it for no delivery"
        )
    policy = getattr(args, "policy", None)
    if policy is not None and not policy.strip():
        return (
            "invalid --policy: expected a path to a TOML policy file "
            "(for example --policy policy.toml); omit it for no assertion"
        )
    if policy is not None and not _is_utf8(policy):
        return (
            "invalid --policy: expected valid UTF-8 path text "
            "(for example --policy policy.toml); omit it for no assertion"
        )
    return None


def base_url_refusal(base_url: str) -> str | None:
    """A one-line refusal when the base URL is not an http(s) URL with a host."""
    if not _is_utf8(base_url):
        return f"invalid base URL {base_url!r}: expected valid UTF-8 text (for example {_BASE_URL_EXAMPLE})"
    try:
        parsed = httpx.URL(base_url)
    except (httpx.InvalidURL, UnicodeError) as exc:
        return f"invalid base URL {base_url!r}: {exc} (for example {_BASE_URL_EXAMPLE})"
    if parsed.scheme.lower() not in _BASE_URL_SCHEMES:
        return (
            f"invalid base URL {base_url!r}: scheme must be http or https (for example {_BASE_URL_EXAMPLE})"
        )
    if not parsed.host:
        return f"invalid base URL {base_url!r}: missing a host (for example {_BASE_URL_EXAMPLE})"
    return None


def async_door_payload(args: argparse.Namespace, payload: dict[str, object]) -> dict[str, object]:
    """Return the payload with async_mode set when --wait, --async or --webhook asks."""
    if not (args.wait or args.async_mode or bool(args.webhook)):
        return payload
    return {**payload, "async_mode": True}


def add_auth_args(parser: argparse.ArgumentParser) -> None:
    """Add the shared --key and --base-url options to one command parser."""
    parser.add_argument("--key", metavar="KEY", help="API key (env CRAWLUTRON_API_KEY).")
    parser.add_argument(
        "--base-url",
        metavar="URL",
        default=None,
        help=f"Service base URL (env CRAWLUTRON_BASE_URL, default {DEFAULT_BASE_URL}).",
    )


def resolve_target(args: argparse.Namespace) -> tuple[str | None, str] | int:
    """Resolve (api_key, base_url), or report a refused base URL and return EXIT_USAGE."""
    api_key = resolve_api_key(args.key)
    base_url = resolve_base_url(DEFAULT_BASE_URL, args.base_url)
    base_refusal = base_url_refusal(base_url)
    if base_refusal is not None:
        report_line(redacted_line(base_refusal))
        return EXIT_USAGE
    return api_key, base_url


@contextmanager
def opened_client(
    client: CrawlClient | None,
    *,
    base_url: str,
    api_key: str | None,
    factory: Callable[..., CrawlClient] = CrawlClient,
) -> Generator[CrawlClient, None, None]:
    """Yield the injected client, or a built one that is closed when the block exits."""
    if client is not None:
        yield client
        return
    owned = factory(base_url=base_url, api_key=api_key, timeout=_DEFAULT_HTTP_TIMEOUT)
    try:
        yield owned
    finally:
        owned.close()


def unusable_accepted_report(body: bytes) -> bytes:
    """The redacted stderr line echoing an accepted body that names no request id."""
    echoed = body.decode("utf-8", errors="surrogateescape")
    return mask_urls_for_display(masked_text(echoed)).encode("utf-8", errors="surrogateescape")
