"""Console entry points: one parser builder and one caller-side connection ladder.

The service URL and API key resolve here so the caller-side copies cannot drift.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import NoReturn

from safe_url._url_syntax import strip_userinfo
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display, redact_urls_in_text

__all__ = [
    "CLIENT_FLAGS",
    "Flag",
    "SafeArgumentParser",
    "console_parser",
    "redacted_text",
    "resolve_api_key",
    "resolve_base_url",
    "without_userinfo",
]


@dataclass(frozen=True)
class Flag:
    """One console flag: its name, help text, and the single knob that differs."""

    name: str
    help: str = ""
    default: str | int | float | None = None
    metavar: str | None = None
    value_type: Callable[[str], object] | None = None
    switch: bool = False
    required: bool = False

    def install(self, parser: argparse.ArgumentParser) -> None:
        """Add this flag to ``parser``."""
        if self.switch:
            parser.add_argument(self.name, action="store_true", help=self.help)
            return
        value_type: Callable[[str], object] = str if self.value_type is None else self.value_type
        parser.add_argument(
            self.name,
            default=self.default,
            metavar=self.metavar,
            type=value_type,
            help=self.help,
            required=self.required,
        )


class SafeArgumentParser(argparse.ArgumentParser):
    """An argument parser whose refusals never echo an operator value unmasked."""

    def error(self, message: str) -> NoReturn:
        """Mask the message, then delegate to argparse's own refusal."""
        super().error(redacted_text(message))


def redacted_text(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    preserve_controls: bool = False,
    keep_fragment: bool = False,
) -> str:
    """The shared redaction seam: URL/text secrets masked per sink."""
    if sink is NameSink.CALLER_VISIBLE:
        return mask_urls_for_display(text, keep_fragment=keep_fragment)
    return redact_urls_in_text(text, keep_fragment=keep_fragment, escape_controls=not preserve_controls)


def without_userinfo(text: str) -> str:
    """The text with authority userinfo removed, using the shared URL parser."""
    return strip_userinfo(text)


def console_parser(prog: str, flags: Sequence[Flag]) -> argparse.ArgumentParser:
    """The console entry point's parser: a program name plus its declared flags."""
    parser = SafeArgumentParser(prog=prog)
    for flag in flags:
        flag.install(parser)
    return parser


def _non_empty(value: str | None) -> str | None:
    """A knob value with empty/whitespace treated as unset (the shell's ``:-``)."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def resolve_base_url(default: str, flag: str | None = None) -> str:
    """The explicit flag, else ``CRAWLUTRON_BASE_URL``, else the caller's documented default."""
    return _non_empty(flag) or _non_empty(os.environ.get("CRAWLUTRON_BASE_URL")) or default


def resolve_api_key(flag: str | None = None) -> str | None:
    """The explicit flag, else ``CRAWLUTRON_API_KEY``.

    Absent is a real value (anonymous). A blank flag is unset exactly as a blank
    env value is, so ``--key "$KEY"`` with an empty var falls through to the env.
    """
    if flag is not None and flag.strip():
        return flag
    return _non_empty(os.environ.get("CRAWLUTRON_API_KEY"))


#: What every console script that calls a service needs: where it is, and who we are.
CLIENT_FLAGS: tuple[Flag, ...] = (
    Flag("--base-url", help="Running service base URL (env CRAWLUTRON_BASE_URL)."),
    Flag("--api-key", help="API key (env CRAWLUTRON_API_KEY).", metavar="KEY"),
)
