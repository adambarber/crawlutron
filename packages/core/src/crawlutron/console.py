"""Console entry points: one parser builder and one caller-side connection ladder.

The service URL and API key resolve here so the caller-side copies cannot drift.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import NoReturn

from safe_url.url_redaction import redacted_marker

__all__ = [
    "CLIENT_FLAGS",
    "Flag",
    "SafeArgumentParser",
    "console_parser",
    "masked_text",
    "resolve_api_key",
    "resolve_base_url",
    "without_userinfo",
]


#: Characters that end an authority span.
_AUTHORITY_STOPS = "/?#"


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
        super().error(masked_text(message))


def masked_text(text: str) -> str:
    """Mask authority userinfo in every span; whitespace runs and punctuation stay.

    Over-masking a diagnostic is accepted: a credential must never survive.
    """
    masked = text
    shift = 0
    for at in [index for index, character in enumerate(text) if character == "@"]:
        current = at + shift
        start = _mask_start(masked, current)
        if start is None:
            continue
        masked = f"{masked[:start]}{redacted_marker()}@{masked[current + 1 :]}"
        shift += len(redacted_marker()) - (current - start)
    return masked


def without_userinfo(text: str) -> str:
    """The text with any authority userinfo removed, so a refusal never echoes one."""
    start, end = _authority_span(text)
    authority = text[start:end]
    at = authority.rfind("@")
    if at < 0:
        return text
    return f"{text[:start]}{authority[at + 1 :]}{text[end:]}"


def _authority_span(text: str) -> tuple[int, int]:
    """The half-open authority span: after any scheme or '//', to the first /?#."""
    start = text.find("://") + 3 if "://" in text else (2 if text.startswith("//") else 0)
    end = len(text)
    for stop in _AUTHORITY_STOPS:
        found = text.find(stop, start)
        if 0 <= found < end:
            end = found
    return start, end


def _mask_start(text: str, at: int) -> int | None:
    """Where masking begins for the '@' at ``at``, or None when it is not userinfo."""
    span = _span_start(text, at)
    for colon in range(at - 1, span - 1, -1):
        if text[colon] == ":" and text[colon + 1 : at].strip():
            return max(_word_start(text, colon), span)
    word = max(_word_start(text, at), span)
    if word < at:
        return word
    return at if _names_a_host(_host_after(text, at)) else None


def _span_start(text: str, at: int) -> int:
    """The start of the authority span holding ``at``: after the last marker or stop."""
    start = 0
    for index in range(at):
        if text[index] in _AUTHORITY_STOPS:
            start = index + 1
    marker = text.rfind("://", 0, at)
    if marker >= 0:
        start = max(start, marker + 3)
    return start


def _word_start(text: str, index: int) -> int:
    """The index after the last whitespace before ``index``."""
    position = index
    while position > 0 and not text[position - 1].isspace():
        position -= 1
    return position


def _host_after(text: str, at: int) -> str:
    """The first whitespace-free token after the '@' at ``at``."""
    host = text[at + 1 :].split()
    return host[0] if host else ""


def _names_a_host(text: str) -> bool:
    """A dotted, ported or bracketed host; a bare word stays prose."""
    return "." in text or ":" in text or text.startswith("[")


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
