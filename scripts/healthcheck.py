"""Container liveness probe: any HTTP answer proves the handler is alive (#2226)."""

from __future__ import annotations

import http.client
import sys
import urllib.parse

_TIMEOUT_SECONDS = 5.0


def _answer(url: str) -> None:
    """Request ``url`` over a direct connection; any response object is an answer.

    ``http.client`` dials the host itself, so a loopback probe can never ride a proxy.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError(f"not an http URL: {url}")
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=_TIMEOUT_SECONDS)
    try:
        connection.request("GET", parts.path or "/")
        connection.getresponse()
    finally:
        connection.close()


def main(argv: list[str]) -> int:
    """Exit 0 when the URL's handler answered at all; 1 when nothing answered."""
    if len(argv) != 2:
        print("usage: healthcheck.py <url>", file=sys.stderr)
        return 1
    url = argv[1]
    try:
        _answer(url)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(f"healthcheck: {url} did not answer: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
