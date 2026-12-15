"""Local usage-door checks and request preparation before dialing the crawl service."""

from __future__ import annotations

import argparse
import math

import httpx

from crawlutron.console import masked_text
from crawlutron.service.error_rendering import mask_urls_for_display

_BASE_URL_SCHEMES = ("http", "https")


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
    if args.webhook is not None and not args.webhook.strip():
        return (
            "invalid --webhook: expected a non-empty URL "
            "(for example --webhook https://example.com/hook); omit it for no delivery"
        )
    return None


def base_url_refusal(base_url: str) -> str | None:
    """A one-line refusal when the base URL is not an http(s) URL with a host."""
    try:
        parsed = httpx.URL(base_url)
    except httpx.InvalidURL as exc:
        return f"invalid base URL {base_url!r}: {exc} (for example http://127.0.0.1:8765)"
    if parsed.scheme.lower() not in _BASE_URL_SCHEMES:
        return (
            f"invalid base URL {base_url!r}: scheme must be http or https (for example http://127.0.0.1:8765)"
        )
    if not parsed.host:
        return f"invalid base URL {base_url!r}: missing a host (for example http://127.0.0.1:8765)"
    return None


def async_door_payload(args: argparse.Namespace, payload: dict[str, object]) -> dict[str, object]:
    """Return the payload with async_mode set when --wait, --async or --webhook asks."""
    if not (args.wait or args.async_mode or bool(args.webhook)):
        return payload
    return {**payload, "async_mode": True}


def unusable_accepted_report(body: bytes) -> bytes:
    """The redacted stderr line echoing an accepted body that names no request id."""
    echoed = body.decode("utf-8", errors="surrogateescape")
    return mask_urls_for_display(masked_text(echoed)).encode("utf-8", errors="surrogateescape")
