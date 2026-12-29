"""JS endpoints: fetch/axios/$.ajax/xhr.open literals admitted via safe_url.

A regex heuristic over script bodies (no JS parser); a URL in a comment is
still admitted; results are deduped and capped.
"""

from __future__ import annotations

from collections.abc import Callable

from crawlutron_extract._html_common import prepare
from crawlutron_extract.limits import ExtractLimits
from crawlutron_extract.url_carrier import project_reference
from safe_url import HostPolicy, NormalizedUrl

__all__ = ["extract_js_endpoints"]

_WHITESPACE = frozenset(
    " \t\n\r\v\f\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def _is_ws(ch: str) -> bool:
    return ch in _WHITESPACE


def _skip_ws(text: str, index: int) -> int:
    while index < len(text) and _is_ws(text[index]):
        index += 1
    return index


def _is_word_char(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


def _ci_eq(text: str, index: int, token: str) -> bool:
    end = index + len(token)
    return end <= len(text) and text[index:end].casefold() == token


def _scan_quoted_literal(text: str, index: int) -> str | None:
    if index >= len(text) or text[index] not in ('"', "'"):
        return None
    index += 1
    start = index
    while index < len(text) and text[index] not in ('"', "'"):
        index += 1
    if index >= len(text):
        return None
    return text[start:index]


def _scan_backtick_literal(text: str, index: int) -> str | None:
    if index >= len(text) or text[index] != "`":
        return None
    index += 1
    start = index
    while index < len(text) and text[index] != "`":
        index += 1
    if index >= len(text):
        return None
    return text[start:index]


def _match_fetch_like_prefix(text: str, index: int) -> int | None:
    """Return index after a fetch/axios.<word>/$.ajax prefix, else None."""
    if _ci_eq(text, index, "fetch"):
        return index + 5
    if _ci_eq(text, index, "axios."):
        j = index + 6
        if j < len(text) and _is_word_char(text[j]):
            while j < len(text) and _is_word_char(text[j]):
                j += 1
            return j
        return None
    if text[index] == "$" and _ci_eq(text, index + 1, ".ajax"):
        return index + 6
    return None


def _match_xhr_open_prefix(text: str, index: int) -> int | None:
    """Return index after xhr.open/xmlhttprequest.open prefix, else None."""
    if _ci_eq(text, index, "xmlhttprequest.open"):
        return index + len("xmlhttprequest.open")
    if _ci_eq(text, index, "xhr.open"):
        return index + len("xhr.open")
    return None


def _match_fetch_or_xhr_prefix(text: str, index: int) -> int | None:
    end = _match_fetch_like_prefix(text, index)
    if end is not None:
        return end
    return _match_xhr_open_prefix(text, index)


def _parse_xhr_open_args(text: str, index: int) -> str | None:
    # method arg: quote, [A-Z]+ (case-insensitive letters), quote
    if index >= len(text) or text[index] not in ('"', "'"):
        return None
    index += 1
    method_start = index
    while index < len(text) and text[index].isalpha():
        index += 1
    if index == method_start or index >= len(text) or text[index] not in ('"', "'"):
        return None
    index += 1
    index = _skip_ws(text, index)
    if index >= len(text) or text[index] != ",":
        return None
    index = _skip_ws(text, index + 1)
    return _scan_quoted_literal(text, index)


def _iter_literals(
    text: str,
    match_prefix: Callable[[str, int], int | None],
    parse_args: Callable[[str, int], str | None],
) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(text):
        end = match_prefix(text, i)
        if end is None:
            i += 1
            continue
        j = _skip_ws(text, end)
        if j >= len(text) or text[j] != "(":
            i += 1
            continue
        literal = parse_args(text, _skip_ws(text, j + 1))
        if literal is None:
            i += 1
            continue
        out.append(literal)
        i += 1
    return out


def extract_js_endpoints(
    html: bytes | str,
    source_url: str | NormalizedUrl | None,
    *,
    limits: ExtractLimits | None = None,
) -> list[NormalizedUrl]:
    """Admitted JS endpoint URLs, in first-seen order, deduped and capped."""
    text, base, limits = prepare(html, source_url, limits)

    endpoints: list[NormalizedUrl] = []
    seen: set[str] = set()
    for literal in (
        *_iter_literals(text, _match_fetch_like_prefix, _scan_quoted_literal),
        *_iter_literals(text, _match_xhr_open_prefix, _parse_xhr_open_args),
        *_iter_literals(text, _match_fetch_or_xhr_prefix, _scan_backtick_literal),
    ):
        literal = literal.strip()
        if not literal:
            continue
        outcome = project_reference(
            literal,
            base=base,
            policy=HostPolicy.unrestricted(),
            keep_fragment=True,
        )
        admitted = outcome.resolved if outcome.refusal is None else None
        if admitted is None or admitted.raw in seen:
            continue
        seen.add(admitted.raw)
        if len(endpoints) >= limits.max_links:
            return endpoints
        endpoints.append(admitted)
    return endpoints
