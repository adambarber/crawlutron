"""The one typed policy-file path door: strip, validate text, and refuse by name."""

from __future__ import annotations

import unicodedata

from crawlutron.console import redacted_text

PATH_REFUSAL = "policy_file_path_refusal"
INVALID_UTF8_LINE = (
    "expected valid UTF-8 path text (for example --policy policy.toml); omit it for no assertion"
)
INVALID_CONTROL_LINE = (
    "expected a path without control characters (for example --policy policy.toml); omit it for no assertion"
)


class PolicyRefusal(ValueError):
    """Base class for every named policy-file refusal a door may render."""

    reason: str


class PolicyPathRefusal(PolicyRefusal):
    """One shared path-text refusal carrying its redacted rendered line."""

    def __init__(self, detail: str, *, reason: str = PATH_REFUSAL) -> None:
        self.reason = reason
        self.detail = redacted_text(detail)
        super().__init__(redacted_text(f"{reason}: {detail}"))

    @property
    def token(self) -> str:
        """The first token of the rendered refusal, pinned to ``reason``."""
        return self.reason


def ensure_policy_path_text(raw: str) -> str:
    """Validate path text: UTF-8 encodable, with no embedded Cc control characters."""
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        raise PolicyPathRefusal(INVALID_UTF8_LINE) from None
    if any(unicodedata.category(char) == "Cc" for char in raw):
        raise PolicyPathRefusal(INVALID_CONTROL_LINE)
    return raw


def resolve_policy_path(raw: str | None) -> str | None:
    """The configured policy path: None/blank is unset; strip, then validate text."""
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    return ensure_policy_path_text(stripped)
