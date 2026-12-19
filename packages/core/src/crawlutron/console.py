"""Console entry points: one parser builder and one caller-side connection ladder.

The service URL and API key resolve here so the caller-side copies cannot drift.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import NoReturn

from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display, redact_urls_in_text, redacted_marker

__all__ = [
    "CLIENT_FLAGS",
    "Flag",
    "SafeArgumentParser",
    "console_parser",
    "masked_text",
    "redacted_text",
    "resolve_api_key",
    "resolve_base_url",
    "without_userinfo",
]


#: Characters that end an authority span.
_AUTHORITY_STOPS = "/?#"
#: Characters that bound a credential token before an already-masked marker.
_CREDENTIAL_STOPS = frozenset("\"'<>()[]{}/")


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


def masked_text(text: str) -> str:
    """Mask authority userinfo in every span; whitespace runs and punctuation stay.

    Over-masking a diagnostic is accepted: a credential must never survive. One
    forward pass: every cursor moves right only, so the cost is linear in the text.
    """
    ops: list[tuple[int, int]] = []
    pos = 0
    span = 0
    spaces: list[int] = []
    colons: list[tuple[int, int]] = []
    fed = 0
    while True:
        at = text.find("@", pos)
        for index in range(pos, len(text) if at < 0 else at):
            character = text[index]
            if character in _AUTHORITY_STOPS:
                span, colons, fed = index + 1, [], 0
            elif character.isspace():
                spaces.append(index)
            elif character == ":":
                fed = len(colons)
                if text.startswith("//", index + 1):
                    span, colons, fed = index + 3, [], 0
                else:
                    colons.append((index, spaces[-1] + 1 if spaces else 0))
            else:
                fed = len(colons)
        if at < 0:
            break
        start: int | None = None
        if fed:
            start = max(colons[fed - 1][1], span)
        else:
            word = max(spaces[-1] + 1 if spaces else 0, span)
            if word < at:
                start = word
            elif _names_a_host(_host_after(text, at)):
                start = at
        start = _keep_marker_start(text, at, start)
        if start is not None:
            while ops and ops[-1][0] >= start:
                ops.pop()
            ops.append((start, at))
            while colons and colons[-1][0] >= start:
                colons.pop()
            while spaces and spaces[-1] >= start:
                spaces.pop()
        fed = len(colons)
        pos = at + 1
    result: list[str] = []
    cursor = 0
    for start, at in ops:
        result.append(text[cursor:start])
        result.append(f"{redacted_marker()}@")
        cursor = at + 1
    result.append(text[cursor:])
    return "".join(result)


def _keep_marker_start(text: str, at: int, start: int | None) -> int | None:
    """Keep an already-masked authority span intact unless a username precedes it."""
    marker = redacted_marker()
    marker_start = at - len(marker)
    if start is None or marker_start < 0 or not text.startswith(marker, marker_start):
        return start
    token = marker_start
    while token > 0 and not text[token - 1].isspace() and text[token - 1] not in _CREDENTIAL_STOPS:
        token -= 1
    return token if token < marker_start else None


def redacted_text(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    preserve_controls: bool = False,
    keep_fragment: bool = False,
) -> str:
    """The shared redaction seam: authority userinfo plus URL/query secrets.

    ``sink`` selects LOG (masks code/zipcode, escapes controls unless
    ``preserve_controls``) or CALLER_VISIBLE; ``keep_fragment`` gates fragments.
    """
    masked = masked_text(text)
    if sink is NameSink.CALLER_VISIBLE:
        return mask_urls_for_display(masked, keep_fragment=keep_fragment)
    return redact_urls_in_text(masked, keep_fragment=keep_fragment, escape_controls=not preserve_controls)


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


def _host_after(text: str, at: int) -> str:
    """The first whitespace-free token after the '@' at ``at``, read only up to its end."""
    start = at + 1
    while start < len(text) and text[start].isspace():
        start += 1
    end = start
    while end < len(text) and not text[end].isspace():
        end += 1
    return text[start:end]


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
