"""Top-level dispatch: subcommands, URLs, or a usage error naming a neighbor.

A bare token crawls only when it parses as one; ambiguity is refused, never guessed.
"""

from __future__ import annotations

from difflib import get_close_matches
from urllib.parse import ParseResult, urlparse

from crawlutron.console import diagnostic_text

__all__ = [
    "SUBCOMMANDS",
    "closest_command",
    "crawl_url",
    "looks_like_url",
    "url_advice",
    "usage_error",
]

#: The top-level subcommands `crawlutron` answers to; ``crawl`` is the explicit
#: spelling of the bare-URL convenience.
SUBCOMMANDS = ("crawl", "admit", "up", "service", "mcp", "audit")

#: Schemes a crawl URL may carry. Other schemes (ftp:, file:, javascript:) name
#: other programs, so they refuse.
_URL_SCHEMES = ("http", "https")


def crawl_url(token: str) -> str:
    """The URL the crawl door dials for ``token``, refusing anything else.

    An explicit ``http(s)://host`` wins; a bare ``host.tld`` gets ``https://``.
    Authority userinfo, whitespace, empty labels and non-http schemes refuse.
    """
    if any(char.isspace() for char in token):
        raise ValueError("not a crawl URL: it contains whitespace")
    explicit = "://" in token
    parsed = urlparse(token if explicit else f"https://{token}")
    if explicit and parsed.scheme.lower() not in _URL_SCHEMES:
        raise _refusal(token, "pass http(s)://host")
    _refuse_userinfo(parsed, token)
    host = _checked_hostname(parsed, token)
    _checked_port(parsed, token)
    if not explicit and not _has_host_tld_shape(host):
        raise _refusal(token, "pass http(s)://host or a bare host.tld")
    return token if explicit else f"https://{token}"


def looks_like_url(token: str) -> bool:
    """True when ``crawl_url`` would admit the token."""
    try:
        crawl_url(token)
    except ValueError:
        return False
    return True


def url_advice(token: str) -> str | None:
    """The userinfo refusal line with its --key remedy, or None for any other token."""
    try:
        crawl_url(token)
    except ValueError as error:
        line = str(error)
        if "--key" in line:
            return line
    return None


def _refusal(token: str, reason: str) -> ValueError:
    """One refusal line carrying the reason and the token with its credential masked.

    The quote is faithful except for authority userinfo: a query or fragment stays.
    """
    return ValueError(f"not a crawl URL: {diagnostic_text(token)!r}; {reason}")


def _checked_hostname(parsed: ParseResult, token: str) -> str:
    """The token's host, refusing an absent host or an empty label.

    One trailing root dot is the FQDN spelling and is dropped before the check.
    """
    host = (parsed.hostname or "").removesuffix(".")
    if not host or any(not label for label in host.split(".")):
        raise _refusal(token, "its host is not a name")
    return host


def _refuse_userinfo(parsed: ParseResult, token: str) -> None:
    """Refuse authority userinfo only: a path or query may carry an '@' freely."""
    if parsed.username is not None:
        raise _refusal(token, "URLs carrying userinfo are refused; pass credentials with --key")


def _checked_port(parsed: ParseResult, token: str) -> int | None:
    """The token's port, refusing a non-numeric or non-positive one by name."""
    try:
        port = parsed.port
    except ValueError:
        raise _refusal(token, "its port is not a number") from None
    if port is not None and port < 1:
        raise _refusal(token, "its port is not positive")
    return port


def _has_host_tld_shape(host: str) -> bool:
    """``host.tld`` shape: two-plus labels, the last alphabetic and two-plus chars.

    Shape, not DNS, is checked; an IPv4 literal or a version number never reads
    as a URL because its last label is numeric or one character.
    """
    labels = host.split(".")
    return len(labels) >= 2 and len(labels[-1]) >= 2 and labels[-1].isalpha()


def closest_command(token: str) -> str | None:
    """The known subcommand nearest ``token``, or None when none is close."""
    matches = get_close_matches(token.lower(), SUBCOMMANDS, n=1, cutoff=0.6)
    return matches[0] if matches else None


def usage_error(token: str) -> str:
    """One stderr line: the refusal, the closest command or the valid list."""
    neighbor = closest_command(token)
    valid = ", ".join(SUBCOMMANDS)
    shown = diagnostic_text(token)
    if neighbor is not None:
        return f"crawlutron: unknown command {shown!r}; did you mean '{neighbor}'? valid commands: {valid}"
    return f"crawlutron: unknown command {shown!r}; valid commands: {valid}"
