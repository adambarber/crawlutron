"""Shared assertion helpers for redaction door and component test matrices."""

from __future__ import annotations

from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text

__all__ = [
    "assert_both_doors",
    "assert_fresh_masked_idempotent",
    "assert_quiet_text_doors",
    "assert_text",
    "assert_url",
    "nested_pair",
    "watch_for",
]

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_TEXT_DOORS = (redact_urls_in_text, mask_urls_for_display)
_ESCAPE_FREE_DOORS = (
    lambda value: redact_urls_in_text(value, escape_controls=False),
    mask_urls_for_display,
)


def assert_both_doors(text: str, expected: str) -> None:
    """Both text doors agree on one exact escape-free line."""
    for door in _ESCAPE_FREE_DOORS:
        assert door(text) == expected, text


def assert_fresh_masked_idempotent(rows: list[str]) -> None:
    """Masking a fresh secret row changes it and is idempotent on its output."""
    for text in rows:
        for door in _ESCAPE_FREE_DOORS:
            once = door(text)
            assert once != text, text
            assert door(once) == once, (text, once)


def assert_quiet_text_doors(rows: list[str]) -> None:
    """Quiet rows are byte-identical through both text doors."""
    for text in rows:
        for door in _ESCAPE_FREE_DOORS:
            assert door(text) == text, text


def assert_url(url: str, expected: str, *, keep: bool = False) -> None:
    """Both sinks and direct ``redact_url`` agree on one exact masked URL."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == expected, (url, sink)
        assert redact_url(url, keep_fragment=keep, sink=sink) == expected, (url, sink, keep)


def assert_text(text: str, expected: str, *, keep: bool = True) -> None:
    """Both text doors agree on one exact masked line."""
    for door in _TEXT_DOORS:
        assert door(text, keep_fragment=keep) == expected, (text, door)


def nested_pair(depth: int) -> str:
    """A query pair whose ``?token=SECRET`` is percent-encoded ``depth`` times."""
    value = "%3Ftoken%3DSECRET"
    for _ in range(depth - 1):
        value = value.replace("%", "%25")
    return f"next={value}"


def watch_for(url: str):
    """A minimal WatchState row carrying one URL field for projection tests."""
    from crawlutron.models.watch_state import WatchState

    return WatchState(
        watch_id="w",
        url=url,
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
