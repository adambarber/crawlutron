"""frontier_link_url applies the caller's host policy to every admitted form."""

from __future__ import annotations

from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.service.response_shaping import _WireLink, frontier_link_url
from safe_url.host_policy import HostPolicy
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, admitted, host_policy_for

UNRESTRICTED = UNRESTRICTED_HOST_POLICY
STRICT = host_policy_for("example.com", "")
ANCHOR = "https://example.com/page"
OUTSIDE = "https://outside.example/page"
OTHER = "https://example.com/other"


def _discovered_link(url: str, *, policy: HostPolicy) -> DiscoveredLink:
    normalized = admitted(url, policy=policy)
    source = admitted(ANCHOR, policy=policy)
    return DiscoveredLink(
        url=url,
        normalized_url=normalized,
        text="",
        rel=[],
        source_url=source,
        host=normalized.host,
        is_same_host=normalized.host == source.host,
    )


def _wire_link(url: str) -> _WireLink:
    return {"normalized_url": admitted(url, policy=UNRESTRICTED).raw}


def test_frontier_link_url_discovered_link_stricter_policy_refuses_outside_host():
    """A DiscoveredLink admitted under an unrestricted policy is refused at a strict door."""
    link = _discovered_link(OUTSIDE, policy=UNRESTRICTED)
    assert frontier_link_url(link, policy=STRICT) is None


def test_frontier_link_url_wire_link_strict_refuses_outside_host():
    """A _WireLink is admitted through admit_or_none under the caller's policy."""
    assert frontier_link_url(_wire_link(OUTSIDE), policy=STRICT) is None


def test_frontier_link_url_wire_link_same_policy_admitted():
    """A wire link the caller's policy allows is admitted."""
    admitted = frontier_link_url(_wire_link(OTHER), policy=STRICT)
    assert admitted is not None


def test_frontier_link_url_resolve_against_anchor_looser_caller_strict_refuses_outside():
    """Anchor looser than the caller: the caller's strict policy still refuses an outside link."""
    anchor = admitted(ANCHOR, policy=UNRESTRICTED)
    assert frontier_link_url(_wire_link(OUTSIDE), policy=STRICT, resolve_against=anchor) is None


def test_frontier_link_url_resolve_against_anchor_stricter_caller_looser_not_dropped():
    """Trap cell: a stricter anchor must not drop a link the caller admits.
    Resolving under the anchor's strict policy first would refuse it; resolving under
    the caller's policy admits it."""
    anchor = admitted(ANCHOR, policy=STRICT)
    resolved = frontier_link_url(_wire_link(OUTSIDE), policy=UNRESTRICTED, resolve_against=anchor)
    assert resolved is not None
    assert resolved.policy is UNRESTRICTED


def test_frontier_link_url_discovered_link_same_policy_admitted():
    """Same policy: the door admits the DiscoveredLink's normalized URL."""
    link = _discovered_link(OTHER, policy=STRICT)
    admitted = frontier_link_url(link, policy=STRICT)
    assert admitted is not None
