"""Typed URL identity: one written reference and its policy-free canonical form."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from urllib.parse import parse_qsl, urlencode

from safe_url._url_syntax import (
    Authority,
    ParsedReference,
    ReferenceKind,
    RefusedReference,
    parse_reference,
)

__all__ = [
    "CandidateLocation",
    "CanonicalReference",
    "IdentityForm",
    "PairCandidate",
    "UrlIdentity",
    "WrittenReference",
    "remove_dot_segments",
]

_QUERY_TEXT_BOUND = 8192
_QUERY_PAIR_BOUND = 256


class IdentityForm(StrEnum):
    """Which spelling of a URL yielded a candidate pair."""

    WRITTEN = auto()
    CANONICAL = auto()


class CandidateLocation(StrEnum):
    """Where in the URL a candidate name/value pair was read."""

    AUTHORITY = auto()
    USERINFO = auto()
    PATH = auto()
    QUERY = auto()
    FRAGMENT = auto()
    JOINED_TAIL = auto()
    WHOLE_TEXT = auto()


@dataclass(frozen=True, slots=True)
class PairCandidate:
    """One name/value candidate extracted from one form of a URL identity."""

    part: object
    form: IdentityForm
    name: str
    value: str | None
    location: CandidateLocation


@dataclass(frozen=True, slots=True)
class WrittenReference:
    """The written URL reference as lexed, including its typed refusal when refused."""

    raw: str
    parsed: ParsedReference | RefusedReference


@dataclass(frozen=True, slots=True)
class CanonicalReference:
    """A policy-free canonical lexical form: lower scheme, raw authority, dot path, query."""

    raw: str
    scheme: str
    authority: str
    path: str
    query: str | None
    fragment: str | None


def remove_dot_segments(path: str) -> str:
    """RFC 3986 dot-segment removal, preserving empty and trailing-slash shapes."""
    inp = path
    out = ""
    while inp:
        if inp.startswith("../"):
            inp = inp[3:]
        elif inp.startswith("./"):
            inp = inp[2:]
        elif inp.startswith("/./"):
            inp = "/" + inp[3:]
        elif inp == "/.":
            inp = "/"
        elif inp.startswith("/../"):
            inp = "/" + inp[4:]
            out = out.rsplit("/", 1)[0]
        elif inp == "/..":
            inp = "/"
            out = out.rsplit("/", 1)[0]
        elif inp in (".", ".."):
            inp = ""
        else:
            slash = inp.find("/", 1)
            if slash < 0:
                out += inp
                inp = ""
            else:
                out += inp[:slash]
                inp = inp[slash:]
    return out


def _canonical_query(query: str) -> str | None:
    """Bounded parse_qsl keep-blank canonical query, or None when out of bounds."""
    if not query:
        return None
    if len(query) > _QUERY_TEXT_BOUND:
        return None
    try:
        pairs = parse_qsl(query, keep_blank_values=True, max_num_fields=_QUERY_PAIR_BOUND)
    except ValueError:
        return None
    return urlencode(pairs, doseq=True)


def _build_canonical(parsed: ParsedReference) -> CanonicalReference:
    scheme = (parsed.scheme_written or "").lower()
    authority: Authority | None = parsed.authority
    authority_text = "" if authority is None else authority.raw
    path = remove_dot_segments(parsed.path)
    query = _canonical_query(parsed.query or "")
    fragment = parsed.fragment
    if parsed.kind is ReferenceKind.ABSOLUTE:
        base = f"{scheme}://{authority_text}{path}"
    elif parsed.kind is ReferenceKind.NETWORK_PATH:
        base = f"//{authority_text}{path}"
    else:
        base = f"{authority_text}{path}" if parsed.kind is ReferenceKind.AUTHORITY_FORM else path
    if query is not None:
        base += f"?{query}"
    if fragment is not None:
        base += f"#{fragment}"
    return CanonicalReference(base, scheme, authority_text, path, query, fragment)


@dataclass(frozen=True, slots=True)
class UrlIdentity:
    """One raw URL's written form and policy-free canonical lexical form."""

    raw: str
    written: WrittenReference
    canonical: CanonicalReference | None

    @classmethod
    def of(cls, raw: str) -> UrlIdentity:
        """Build the identity of ``raw`` without applying any host policy."""
        parsed = parse_reference(raw, allow_bare=False)
        written = WrittenReference(raw, parsed)
        canonical = None if isinstance(parsed, RefusedReference) else _build_canonical(parsed)
        return cls(raw, written, canonical)
