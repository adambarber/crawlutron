"""The pre-rewrite ``masked_text`` algorithm, frozen as an oracle: verbatim from
``packages/core/src/crawlutron/console.py`` at ``40be4e3bd``, so the one-pass version is
proven against the shipped behaviour rather than a re-derivation. Quadratic by design.
"""

from __future__ import annotations

from safe_url.url_redaction import redacted_marker

__all__ = ["legacy_masked_text"]

#: Characters that end an authority span (the same literal, read from the frozen source).
_AUTHORITY_STOPS = "/?#"


def legacy_masked_text(text: str) -> str:
    """Mask authority userinfo in every span, one full-string rebuild per '@'."""
    masked = text
    shift = 0
    for at in [index for index, character in enumerate(text) if character == "@"]:
        current = at + shift
        start = _legacy_mask_start(masked, current)
        if start is None:
            continue
        masked = f"{masked[:start]}{redacted_marker()}@{masked[current + 1 :]}"
        shift += len(redacted_marker()) - (current - start)
    return masked


def _legacy_mask_start(text: str, at: int) -> int | None:
    """Where masking begins for the '@' at ``at``, or None when it is not userinfo."""
    span = _legacy_span_start(text, at)
    for colon in range(at - 1, span - 1, -1):
        if text[colon] == ":" and text[colon + 1 : at].strip():
            return max(_legacy_word_start(text, colon), span)
    word = max(_legacy_word_start(text, at), span)
    if word < at:
        return word
    return at if _names_a_host(_legacy_host_after(text, at)) else None


def _legacy_span_start(text: str, at: int) -> int:
    """The start of the authority span holding ``at``: after the last marker or stop."""
    start = 0
    for index in range(at):
        if text[index] in _AUTHORITY_STOPS:
            start = index + 1
    marker = text.rfind("://", 0, at)
    if marker >= 0:
        start = max(start, marker + 3)
    return start


def _legacy_word_start(text: str, index: int) -> int:
    """The index after the last whitespace before ``index``."""
    position = index
    while position > 0 and not text[position - 1].isspace():
        position -= 1
    return position


def _legacy_host_after(text: str, at: int) -> str:
    """The first whitespace-free token after the '@' at ``at``."""
    host = text[at + 1 :].split()
    return host[0] if host else ""


def _names_a_host(text: str) -> bool:
    """A dotted, ported or bracketed host; a bare word stays prose."""
    return "." in text or ":" in text or text.startswith("[")
