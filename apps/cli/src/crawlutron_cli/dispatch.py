"""Top-level dispatch: subcommands, URLs, or a usage error naming a neighbor.

A bare token crawls only when it parses as one; ambiguity is refused, never guessed.
"""

from __future__ import annotations

from difflib import get_close_matches
from urllib.parse import ParseResult, urlparse

__all__ = ["SUBCOMMANDS", "closest_command", "crawl_url", "looks_like_url", "usage_error"]

#: The top-level subcommands `crawlutron` answers to; ``crawl`` is the explicit
#: spelling of the bare-URL convenience.
SUBCOMMANDS = ("crawl", "up", "service")

#: Schemes a crawl URL may carry. Other schemes (ftp:, file:, javascript:) name
#: other programs, so they refuse.
_URL_SCHEMES = ("http", "https")


def crawl_url(token: str) -> str:
    """The URL the crawl door dials for ``token``, refusing anything else.

    An explicit ``http(s)://host`` wins; a bare ``host.tld`` gets ``https://``.
    Userinfo, whitespace, empty labels and non-http schemes refuse CLI-side.
    """
    if "@" in token:
        raise ValueError("URLs carrying userinfo are refused; pass credentials with --key")
    if any(char.isspace() for char in token):
        raise ValueError(f"not a crawl URL: {token!r} contains whitespace")
    if "://" in token:
        parsed = urlparse(token)
        if parsed.scheme.lower() not in _URL_SCHEMES or not parsed.hostname:
            raise ValueError(f"not a crawl URL: {token!r}; pass http(s)://host")
        _checked_port(parsed, token)
        return token
    if not _has_host_tld_shape(token):
        raise ValueError(f"not a crawl URL: {token!r}; pass http(s)://host or a bare host.tld")
    return f"https://{token}"


def looks_like_url(token: str) -> bool:
    """True when ``crawl_url`` would admit the token."""
    try:
        crawl_url(token)
    except ValueError:
        return False
    return True


def _checked_port(parsed: ParseResult, token: str) -> int | None:
    """The token's port, refusing a non-numeric or non-positive one by name."""
    try:
        port = parsed.port
    except ValueError:
        raise ValueError(f"not a crawl URL: {token!r}; its port is not a number") from None
    if port is not None and port < 1:
        raise ValueError(f"not a crawl URL: {token!r}; its port is not positive")
    return port


def _has_host_tld_shape(token: str) -> bool:
    """``host.tld[:port]`` shape: two-plus non-empty labels, an alphabetic TLD.

    Shape, not DNS, is checked; an IPv4 literal or a version number never reads
    as a URL because its last label is numeric or one character.
    """
    parsed = urlparse(f"https://{token}")
    try:
        _checked_port(parsed, token)
    except ValueError:
        return False
    labels = (parsed.hostname or "").split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    tld = labels[-1]
    return len(tld) >= 2 and tld.isalpha()


def closest_command(token: str) -> str | None:
    """The known subcommand nearest ``token``, or None when none is close."""
    matches = get_close_matches(token.lower(), SUBCOMMANDS, n=1, cutoff=0.6)
    return matches[0] if matches else None


def usage_error(token: str) -> str:
    """One stderr line: the refusal, the closest command or the valid list."""
    neighbor = closest_command(token)
    valid = ", ".join(SUBCOMMANDS)
    if neighbor is not None:
        return f"crawlutron: unknown command {token!r}; did you mean '{neighbor}'? valid commands: {valid}"
    return f"crawlutron: unknown command {token!r}; valid commands: {valid}"
