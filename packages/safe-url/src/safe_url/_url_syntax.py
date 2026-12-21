"""One finite lexical parser for URL references and their authority parts.

Lexing only: no DNS, no policy, no encoding decisions. Every component is a slice
of the written input so quiet references round-trip byte for byte.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from html import unescape
from urllib.parse import unquote_plus

from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion

__all__ = [
    "Authority",
    "HostPort",
    "ParsedReference",
    "ReferenceKind",
    "RefusedReference",
    "UnparseableReason",
    "decode_states",
    "parse_authority",
    "parse_reference",
    "run_hostport_trouble",
    "strip_userinfo",
    "written_userinfo",
]

_DECODE_ROUNDS = 16
_FIELD_MARKS = "&"


class ReferenceKind(StrEnum):
    """The lexical shapes a parsed URL reference can take."""

    ABSOLUTE = "absolute"
    NETWORK_PATH = "network_path"
    AUTHORITY_FORM = "authority_form"
    RELATIVE = "relative"


class UnparseableReason(StrEnum):
    """Why the lexical decision table refused a written reference."""

    CONTROL_BEARING = "control_bearing"
    NOT_A_REFERENCE = "not_a_reference"
    MALFORMED = "malformed"


@dataclass(frozen=True, slots=True)
class HostPort:
    """An authority host and its optional numeric port, both as written."""

    host: str
    port: str | None


@dataclass(frozen=True, slots=True)
class Authority:
    """The written authority, split at its last ``@`` and parsed host:port."""

    userinfo: str | None
    hostport: HostPort | None
    raw: str


@dataclass(frozen=True, slots=True)
class ParsedReference:
    """One reference's written component slices plus its scheme spelling."""

    kind: ReferenceKind
    prefix: str
    authority: Authority | None
    path: str
    query: str | None
    fragment: str | None
    scheme_written: str | None


@dataclass(frozen=True, slots=True)
class RefusedReference:
    """A written reference refused by the lexical table, carrying its typed reason."""

    reason: UnparseableReason
    raw: str


def _has_control(text: str) -> bool:
    """True for whitespace and C0/DEL/C1 controls that can never ride a reference."""
    if text.isprintable() and " " not in text:
        return False
    return any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 or 0x80 <= ord(char) <= 0x9F for char in text
    )


def decode_states(text: str) -> tuple[list[str], bool]:
    """Bounded percent/entity decode states and whether the text converged."""
    if "%" not in text and "&" not in text and "+" not in text:
        return [text], True
    states = [text]
    for _ in range(_DECODE_ROUNDS):
        decoded = unescape(unquote_plus(states[-1]))
        if decoded == states[-1]:
            return states, True
        states.append(decoded)
    return states, False


def _is_scheme_char(char: str, *, first: bool) -> bool:
    if not char.isascii():
        return False
    if first:
        return char.isalpha()
    return char.isalnum() or char in "+.-"


def _is_digits(text: str) -> bool:
    return bool(text) and all(char.isascii() and char.isdigit() for char in text)


def _parse_hostport(text: str) -> HostPort | None:
    """Parse one hostport with bracketed IPv6 or one numeric port colon."""
    if not text:
        return None
    if text[0] == "[":
        close = text.find("]")
        if close <= 1:
            return None
        host = text[1:close]
        rest = text[close + 1 :]
        if not rest:
            return HostPort(host, None)
        if not rest.startswith(":"):
            return None
        digits = rest[1:]
        if not _is_digits(digits):
            return None
        return HostPort(host, digits)
    colon = text.find(":")
    if colon < 0:
        return HostPort(text, None)
    if text.find(":", colon + 1) >= 0:
        return None
    host, digits = text[:colon], text[colon + 1 :]
    if not host or not _is_digits(digits):
        return None
    return HostPort(host, digits)


def parse_authority(raw: str) -> Authority:
    """Split the last ``@`` into userinfo and parse host:port; malformed fails closed."""
    at = raw.rfind("@")
    if at < 0:
        return Authority(None, _parse_hostport(raw), raw)
    return Authority(raw[:at], _parse_hostport(raw[at + 1 :]), raw)


def _slice_tail(rest: str) -> tuple[str, str | None, str | None]:
    """Split ``path?query#fragment`` boundaries; slices stay exactly as written."""
    path_end = len(rest)
    for mark in "?#":
        found = rest.find(mark)
        if 0 <= found < path_end:
            path_end = found
    path = rest[:path_end]
    query: str | None = None
    fragment: str | None = None
    cursor = path_end
    if cursor < len(rest) and rest[cursor] == "?":
        end = rest.find("#", cursor + 1)
        end = len(rest) if end < 0 else end
        query = rest[cursor + 1 : end]
        cursor = end
    if cursor < len(rest) and rest[cursor] == "#":
        fragment = rest[cursor + 1 :]
    return path, query, fragment


def _authority_end(text: str) -> int:
    end = len(text)
    for mark in "/?#":
        found = text.find(mark)
        if 0 <= found < end:
            end = found
    return end


def _scheme_length(raw: str) -> int | None:
    """Index of the ``:`` in a leading valid scheme://, or None."""
    for index, char in enumerate(raw):
        if char == ":":
            if raw[index : index + 3] != "://":
                return None
            return index if index > 0 else None
        if not _is_scheme_char(char, first=index == 0):
            return None
    return None


def _authority_reference(
    raw: str, kind: ReferenceKind, prefix: str, rest: str, scheme: str | None
) -> ParsedReference | RefusedReference:
    authority_text = rest[: _authority_end(rest)]
    if not authority_text:
        return RefusedReference(UnparseableReason.MALFORMED, raw)
    authority = parse_authority(authority_text)
    if authority.hostport is None:
        return RefusedReference(UnparseableReason.MALFORMED, raw)
    path, query, fragment = _slice_tail(rest[len(authority_text) :])
    return ParsedReference(kind, prefix, authority, path, query, fragment, scheme)


def _is_relative_head(raw: str) -> bool:
    return raw.startswith(("/", "./", "../", "?", "#"))


def parse_reference(raw: str, *, allow_bare: bool) -> ParsedReference | RefusedReference:
    """Parse one written reference by an explicit, finite decision table."""
    if not raw:
        return RefusedReference(UnparseableReason.NOT_A_REFERENCE, raw)
    if _has_control(raw):
        return RefusedReference(UnparseableReason.CONTROL_BEARING, raw)
    scheme_end = _scheme_length(raw)
    if scheme_end is not None:
        scheme = raw[:scheme_end]
        return _authority_reference(
            raw, ReferenceKind.ABSOLUTE, raw[: scheme_end + 3], raw[scheme_end + 3 :], scheme
        )
    if raw.startswith("//"):
        return _authority_reference(raw, ReferenceKind.NETWORK_PATH, "//", raw[2:], None)
    if raw.startswith("["):
        authority = parse_authority(raw[: _authority_end(raw)])
        if authority.hostport is None:
            return RefusedReference(UnparseableReason.MALFORMED, raw)
        path, query, fragment = _slice_tail(raw[len(raw[: _authority_end(raw)]) :])
        return ParsedReference(ReferenceKind.AUTHORITY_FORM, "", authority, path, query, fragment, None)
    if _is_relative_head(raw) or allow_bare:
        path, query, fragment = _slice_tail(raw)
        return ParsedReference(ReferenceKind.RELATIVE, "", None, path, query, fragment, None)
    return RefusedReference(UnparseableReason.NOT_A_REFERENCE, raw)


def _fields(text: str) -> list[str]:
    for mark in _FIELD_MARKS:
        text = text.replace(mark, "\x00")
    return text.split("\x00")


def _scan_trouble(text: str, sink: NameSink) -> bool:
    """Whether one authority text carries a secret pair or ambiguous encoding."""
    states, converged = decode_states(text)
    if not converged:
        return True
    for state in states:
        for piece in _fields(state):
            names = piece.split("=")
            if len(names) > 1:
                for name in names[:-1]:
                    if _opinion(name, sink=sink):
                        return True
            elif _opinion(piece, sink=sink):
                return True
    return False


def run_hostport_trouble(hostport: str, *, sink: NameSink = NameSink.LOG) -> bool:
    """True when a hostport string carries pair-shaped secret vocabulary."""
    if _has_control(hostport):
        return True
    if not any(char in hostport for char in "=%&;"):
        return False
    return _scan_trouble(hostport, sink)


def _scheme_or_network_region(raw: str) -> tuple[str, str] | None:
    scheme_end = _scheme_length(raw)
    if scheme_end is not None:
        return raw[: scheme_end + 3], raw[scheme_end + 3 :]
    if raw.startswith("//"):
        return "//", raw[2:]
    if raw.startswith("["):
        return "", raw
    return None


def written_userinfo(raw: str) -> str | None:
    """The last-@ userinfo slice of the written authority, lexed even with controls."""
    region = _scheme_or_network_region(raw)
    if region is None:
        return None
    _prefix, rest = region
    authority_text = rest[: _authority_end(rest)]
    if not authority_text:
        return None
    return parse_authority(authority_text).userinfo


def strip_userinfo(text: str) -> str:
    """The text with raw authority userinfo removed, using the same authority grammar."""
    parsed = parse_reference(text, allow_bare=False)
    if isinstance(parsed, ParsedReference):
        if parsed.authority is not None:
            if parsed.authority.userinfo is None:
                return text
            hostport = parsed.authority.raw.rpartition("@")[2]
            suffix = parsed.path
            if parsed.query is not None:
                suffix += f"?{parsed.query}"
            if parsed.fragment is not None:
                suffix += f"#{parsed.fragment}"
            return f"{parsed.prefix}{hostport}{suffix}"
        return text
    region = _scheme_or_network_region(text)
    if region is not None:
        prefix, rest = region
        end = _authority_end(rest)
        authority = rest[:end]
        at = authority.rfind("@")
        if at < 0:
            return text
        return f"{prefix}{authority[at + 1 :]}{rest[end:]}"
    end = min((pos for mark in "/?#" if (pos := text.find(mark)) >= 0), default=len(text))
    at = text.rfind("@", 0, end)
    if at >= 0:
        return text[at + 1 :]
    return text
