"""Top-level dispatch: subcommands, URLs, or a usage error naming a neighbor.

A bare token crawls only when it parses as one; ambiguity is refused, never guessed.
"""

from __future__ import annotations

from difflib import get_close_matches
from urllib.parse import urlparse

__all__ = ["SUBCOMMANDS", "closest_command", "looks_like_url", "usage_error"]

#: The top-level subcommands `crawlutron` answers to; ``crawl`` is the explicit
#: spelling of the bare-URL convenience.
SUBCOMMANDS = ("crawl", "up", "service")

#: Schemes a bare token may carry and still count as a crawl URL. Other schemes
#: (ftp:, file:, javascript:) name other programs, so they refuse.
_URL_SCHEMES = ("http", "https")


def looks_like_url(token: str) -> bool:
    """True when a bare token parses as a URL the crawl door accepts."""
    parsed = urlparse(token)
    if parsed.scheme.lower() in _URL_SCHEMES and parsed.netloc:
        return True
    if parsed.scheme:
        return False
    return _has_host_tld_shape(token)


def _has_host_tld_shape(token: str) -> bool:
    """``host.tld`` shape, checked without the regex engine: at least two labels
    separated by dots, the last alphabetic and two-plus characters, so an IPv4
    literal or a version number never reads as a URL. Shape, not DNS, is checked.
    """
    body = token.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].lower()
    labels = body.split(".")
    if len(labels) < 2:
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
