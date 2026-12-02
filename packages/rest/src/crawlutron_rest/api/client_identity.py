"""The anonymous meter's client identity (#741): the one door that ever reads a forwarded header.

``metered_peer`` is the only forwarded-header reader in the codebase (pinned by
``tests/invariants/test_forwarded_header_authority.py``), so every trust edge is auditable here.
"""

from __future__ import annotations

from fastapi import Request

from crawlutron.config.env import get_env_count
from crawlutron_rest.api.credentials import remote_host

_XFF_HEADER = "x-forwarded-for"


def trusted_proxy_hops() -> int:
    """The declared trusted-proxy hop count; 0, the default, trusts no forwarded header."""
    return get_env_count(
        "CRAWLUTRON_TRUSTED_PROXY_HOPS",
        0,
        logger_name=__name__,
        warning="trusted proxy hops ENABLED via %s=%r: the anonymous meter trusts that hop's "
        "X-Forwarded-For entry; keep the hop count exact",
    )


# Warn at import when the hatch is enabled; the per-request read re-honors a change.
_ = trusted_proxy_hops()


def forwarded_peer(request: Request, hops: int) -> str | None:
    """The rightmost X-Forwarded-For entry ``hops`` back, or None when the header is unusable.

    ``hops == 0`` reads no header at all, a malformed or absent header declines, and a
    chain shorter than the declared hops resolves to its leftmost (originating) entry.
    """
    if hops <= 0:
        return None
    raw = request.headers.get(_XFF_HEADER)
    if not raw:
        return None
    entries = [entry.strip() for entry in raw.split(",")]
    if any(not entry for entry in entries):
        return None
    return entries[-min(hops, len(entries))]


def metered_peer(request: Request) -> str | None:
    """The anonymous bucket identity: a trusted hop's entry when declared, else the direct peer."""
    return forwarded_peer(request, trusted_proxy_hops()) or remote_host(request)
