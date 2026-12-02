"""Startup bind posture: what a listen address may carry.

The private-target hatch is process-global, so it may only ride a loopback bind;
every reachable bind keeps the hatch off or refuses to start.
"""

from __future__ import annotations

import logging

from crawlutron.vocabulary.identity import SERVICE_ID
from safe_url.address_class import is_loopback_bind
from safe_url.host_policy import allow_private_targets

__all__ = ["refuse_private_targets_on_exposed_bind", "warn_if_bound_off_loopback"]


def warn_if_bound_off_loopback(host: str) -> None:
    """Warn at startup when the API is reachable from off the machine."""
    if is_loopback_bind(host):
        return
    logging.getLogger(SERVICE_ID).warning(
        "Binding to %s exposes the crawl API on the network; anonymous callers "
        "share the default bucket and issuance/revocation need CRAWLUTRON_KEY_ADMIN_TOKEN. "
        "Bind 127.0.0.1, or publish only to loopback as docker-compose.yml does.",
        (host or "").strip(),
    )


def refuse_private_targets_on_exposed_bind(host: str) -> None:
    """Refuse to start with the private-target hatch on a reachable bind.

    The hatch is process-global and every caller inherits it, so an exposed bind
    plus the hatch is an open SSRF door; loopback stays the operator's posture.
    """
    if is_loopback_bind(host):
        return
    if not allow_private_targets():
        return
    environment = host.strip() or "<unset>"
    raise RuntimeError(
        f"CRAWLUTRON_ALLOW_PRIVATE_TARGETS is set but the service binds {environment}: "
        "the private-target hatch is process-global and would admit private targets for "
        "anonymous callers. Unset it, or bind 127.0.0.1."
    )
