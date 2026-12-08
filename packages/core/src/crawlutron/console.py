"""Console entry points: one parser builder and one caller-side connection ladder.

The service URL and API key resolve here so the caller-side copies cannot drift.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import groupby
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
        super().error(masked_text(message))


def masked_text(text: str) -> str:
    """Mask authority userinfo in every word; whitespace runs and punctuation stay."""
    runs = ["".join(group) for _key, group in groupby(text, key=str.isspace)]
    masked = [run if run[:1].isspace() else _masked_word(run) for run in runs]
    for index, run in enumerate(runs):
        if run.startswith("@") and index >= 2 and ":" in runs[index - 2]:
            masked[index - 2] = redacted_marker()
    return "".join(masked)


def _masked_word(word: str) -> str:
    """One word with authority userinfo replaced wherever an authority carries one."""
    head, separator, tail = word.partition("://")
    if separator and "@" in head:
        _prefix, _, host = head.rpartition("@")
        word = f"{redacted_marker()}@{host}{separator}{tail}"
    start = word.find("://") + 3 if "://" in word else (2 if word.startswith("//") else 0)
    slash = word.find("/", start)
    authority_end = len(word) if slash < 0 else slash
    at = word.rfind("@", start, authority_end)
    if at < 0:
        return word
    return f"{word[:start]}{redacted_marker()}@{word[at + 1 :]}"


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
