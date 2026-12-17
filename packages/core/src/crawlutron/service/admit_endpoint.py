"""``POST /v1/admit`` — the pre-flight admission contract.

The base check (``check_robots=false``) is pure: no I/O, no quota, no store
writes; the only I/O path is the opt-in robots check through the shared loader.
"""

from __future__ import annotations

import logging

from crawlutron.models.admit_request import AdmitRequest
from crawlutron.models.admit_response import (
    AdmitChecks,
    AdmitCheckState,
    AdmitCheckStates,
    AdmitReason,
    AdmitResponse,
)
from crawlutron.transport.fetchers import default_http_fetcher
from crawlutron.transport.robots import load_robots_rules, robots_allows
from safe_url.host_policy import HostPolicy, host_egress_reason, host_policy_reason
from safe_url.normalized_url import NormalizedUrl, admit_with_reason

logger = logging.getLogger(__name__)

#: The per-check table's keys, in the order the checks run.
_CHECK_KEYS = ("url", "host_policy", "egress", "robots")

#: The constructor's structural refusals, which name the url check itself.
_URL_CHECK_REASONS = frozenset(
    {
        "invalid_url",
        "unsupported_scheme",
        "userinfo_refused",
        "ipvfuture_refused",
        "invalid_port",
        "invalid_idn_host",
    }
)

#: The reason vocabulary, as a table: an unknown reason is a KeyError, not a
#: silently widened value -- the breakdown cannot name anything un-declared.
_REASON_TABLE: dict[str, AdmitReason] = {
    "invalid_url": "invalid_url",
    "unsupported_scheme": "unsupported_scheme",
    "userinfo_refused": "userinfo_refused",
    "ipvfuture_refused": "ipvfuture_refused",
    "invalid_port": "invalid_port",
    "invalid_idn_host": "invalid_idn_host",
    "host_denied": "host_denied",
    "host_not_allowed": "host_not_allowed",
    "private_network_target": "private_network_target",
    "port_denied": "port_denied",
    "port_not_allowed": "port_not_allowed",
    "robots_disallowed": "robots_disallowed",
}


def _reason(reason: str) -> AdmitReason:
    return _REASON_TABLE[reason]


def known_reasons() -> frozenset[str]:
    """The closed refusal vocabulary this endpoint reports -- the public door
    the producer->table loop gate reads instead of the private table."""
    return frozenset(_REASON_TABLE)


def _blank_checks() -> AdmitChecks:
    return {key: None for key in _CHECK_KEYS}


def _blank_states() -> AdmitCheckStates:
    return {key: "not_run" for key in _CHECK_KEYS}


def _state(reason: AdmitReason | None) -> AdmitCheckState:
    """The tri-state of a check that ran: pass when None, refused:<reason> otherwise."""
    return "pass" if reason is None else f"refused:{reason}"


def _slot_for(reason: str | None) -> str:
    """Which check a constructor refusal belongs to: structural ones are the url
    check; the host ones are the constructor's own policy/egress call order."""
    if reason in _URL_CHECK_REASONS:
        return "url"
    if reason == "host_denied" or reason == "host_not_allowed":
        return "host_policy"
    return "egress"


def _refuse(
    checks: AdmitChecks,
    states: AdmitCheckStates,
    *,
    canonical: NormalizedUrl | None,
    robots_truncated: bool | None = None,
) -> AdmitResponse:
    """The breakdown IS the verdict: the first refused check names the outcome."""
    reason: AdmitReason = "invalid_url"
    for value in checks.values():
        if value is not None:
            reason = value
            break
    return AdmitResponse(
        admitted=False,
        classification=reason,
        canonical_url=canonical,
        checks=checks,
        check_states=states,
        robots_truncated=robots_truncated,
    )


def _admit_pure(
    normalized: NormalizedUrl, *, policy: HostPolicy, checks: AdmitChecks, states: AdmitCheckStates
) -> AdmitResponse:
    """The host-policy and egress arms, in the constructor's own order."""
    policy_reason = host_policy_reason(normalized.host, policy=policy)
    checks["host_policy"] = None if policy_reason is None else _reason(policy_reason)
    states["host_policy"] = _state(checks["host_policy"])
    egress_reason = host_egress_reason(normalized.host)
    checks["egress"] = None if egress_reason is None else _reason(egress_reason)
    states["egress"] = _state(checks["egress"])
    if policy_reason is None and checks["egress"] is None:
        return AdmitResponse(
            admitted=True,
            classification=None,
            canonical_url=normalized,
            checks=checks,
            check_states=states,
        )
    return _refuse(checks, states, canonical=normalized)


async def admit_url(payload: AdmitRequest, *, settings) -> AdmitResponse:
    """Judge one URL and surface the constructor's own reason as data.

    Pure when ``check_robots`` is false; the robots arm is the sole I/O path and
    rides the process-wide TTL cache every robots consumer shares.
    """
    policy = HostPolicy.from_settings(settings)
    normalized, raw_reason = admit_with_reason(payload.url, policy=policy)
    checks = _blank_checks()
    states = _blank_states()
    if normalized is None:
        reason = raw_reason or "invalid_url"
        slot = _slot_for(reason)
        refused = _CHECK_KEYS.index(slot)
        for key in _CHECK_KEYS[:refused]:
            states[key] = "pass"
        checks[slot] = _reason(reason)
        states[slot] = _state(checks[slot])
        return _refuse(checks, states, canonical=None)
    states["url"] = "pass"
    verdict = _admit_pure(normalized, policy=policy, checks=checks, states=states)
    if not verdict.admitted or not payload.check_robots:
        return verdict
    rules = await load_robots_rules(
        normalized, default_http_fetcher, int(settings.default_timeout_seconds), policy=policy
    )
    if not robots_allows(normalized, rules.rules):
        checks["robots"] = _reason("robots_disallowed")
        states["robots"] = _state(checks["robots"])
        return _refuse(checks, states, canonical=normalized, robots_truncated=rules.truncated)
    states["robots"] = "pass"
    return AdmitResponse(
        admitted=True,
        classification=None,
        canonical_url=normalized,
        checks=checks,
        check_states=states,
        robots_truncated=rules.truncated,
    )


__all__ = ["admit_url", "known_reasons"]
