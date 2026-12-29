"""The one law for headers on the wire: control characters can end one header
and start another, so every edge refuses C0 controls plus DEL in a VALUE, and
refuses any NAME outside the RFC 7230 token set (separators can split a header).
"""

from __future__ import annotations

from collections.abc import Mapping

__all__ = [
    "reject_injectable_header_name",
    "reject_injectable_header_value",
    "reject_injectable_header_values",
]

_TOKEN_CHARS = frozenset(
    "!#$%&'*+-.^_`|~0123456789"
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
)


def _is_token_name(name: str) -> bool:
    """RFC 7230 tchar+: every character is a legal header-name token char."""
    return name != "" and all(ch in _TOKEN_CHARS for ch in name)


def _has_injectable_control(value: str) -> bool:
    """RFC 7230 CTL: C0 controls and DEL can smuggle wire framing."""
    return any(ord(ch) <= 0x1F or ord(ch) == 0x7F for ch in value)


def reject_injectable_header_name(name: str) -> None:
    """Raise ValueError when the header NAME could smuggle bytes onto the wire."""
    if not _is_token_name(name):
        raise ValueError(
            f"header name '{name}' is not permitted: only RFC 7230 token characters are legal in a "
            "name, so separators, whitespace and control bytes cannot smuggle extra headers onto the wire"
        )


def reject_injectable_header_value(name: str, value: str) -> None:
    """Raise ValueError when ``value`` could smuggle bytes onto the wire; the
    header ``name`` rides the refusal so a caller with many headers can
    bisect the offender.
    """
    if _has_injectable_control(value):
        raise ValueError(
            f"header '{name}' value is not permitted: control bytes can smuggle extra headers onto the wire"
        )


def reject_injectable_header_values(headers: Mapping[str, str]) -> None:
    """Apply the name and value laws to a whole header map, at one edge."""
    for name, value in headers.items():
        reject_injectable_header_name(name)
        reject_injectable_header_value(name, value)
