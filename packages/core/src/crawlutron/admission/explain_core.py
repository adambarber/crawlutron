"""The one admission-verdict seam: shared by admit_endpoint and explain_router."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, cast

from crawlutron.admission.admission_links import remaining_page_capacity
from crawlutron.models.admit_request import AdmitRequest
from crawlutron.models.admit_response import (
    AdmitChecks,
    AdmitCheckState,
    AdmitCheckStates,
    AdmitReason,
    AdmitResponse,
)
from crawlutron.models.explain_request import ExplainRequest
from crawlutron.models.explain_response import (
    ExplainCheck,
    ExplainCheckName,
    ExplainCheckVerdict,
    ExplainExtraRefusal,
    ExplainRefusal,
    ExplainResponse,
    ForecastVerdict,
    StrategyForecast,
)
from crawlutron.transport.fetchers import default_http_fetcher
from crawlutron.transport.robots import RobotsRules, load_robots_rules, robots_allows
from crawlutron.vocabulary.limits import DEFAULT_HTTP_TIMEOUT_SECONDS
from crawlutron.vocabulary.taxonomy import is_transient_classification
from safe_url.host_policy import HostPolicy, host_egress_reason, host_policy_reason
from safe_url.normalized_url import NormalizedUrl, admit_with_reason
from safe_url.scope_match import scope_allows

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings

_RobotsLoader = Callable[..., Awaitable[RobotsRules]]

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
    """The closed refusal vocabulary this core reports."""
    return frozenset(_REASON_TABLE)


def _blank_checks() -> AdmitChecks:
    return {key: None for key in _CHECK_KEYS}


def _blank_states() -> AdmitCheckStates:
    return {key: "not_run" for key in _CHECK_KEYS}


def _state(reason: AdmitReason | None) -> AdmitCheckState:
    """The tri-state of a check that ran: pass when None, refused:<reason> otherwise."""
    return "pass" if reason is None else f"refused:{reason}"


def _slot_for(reason: str | None) -> str:
    """Which check a constructor refusal belongs to."""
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


async def admit_url(
    payload: AdmitRequest,
    *,
    settings: CrawlerSettings | None,
    load_robots: _RobotsLoader | None = None,
) -> AdmitResponse:
    """Judge one URL and surface the constructor's own reason as data."""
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
    loader = load_robots_rules if load_robots is None else load_robots
    timeout_seconds = int(getattr(settings, "default_timeout_seconds", DEFAULT_HTTP_TIMEOUT_SECONDS))
    rules = await loader(normalized, default_http_fetcher, timeout_seconds, policy=policy)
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


def _row(
    name: ExplainCheckName,
    verdict: ExplainCheckVerdict,
    detail: str,
    *,
    io: bool = False,
) -> ExplainCheck:
    """The one ExplainCheck constructor every check row goes through."""
    return ExplainCheck(check=name, verdict=verdict, detail=detail, io=io)


def _state_check(name: ExplainCheckName, state: str, detail_pass: str) -> ExplainCheck:
    if state == "pass":
        return _row(name, ExplainCheckVerdict.passed, detail_pass)
    if state.startswith("refused:"):
        return _row(name, ExplainCheckVerdict.refused, state.removeprefix("refused:"))
    return _row(name, ExplainCheckVerdict.not_run, "not evaluated")


def _host_policy_check(verdict: AdmitResponse) -> ExplainCheck:
    name = ExplainCheckName.host_policy
    for key in ("host_policy", "egress"):
        state = verdict.check_states[key]
        if state.startswith("refused:"):
            return _row(name, ExplainCheckVerdict.refused, state.removeprefix("refused:"))
    if verdict.check_states["host_policy"] == "pass" and verdict.check_states["egress"] == "pass":
        return _row(name, ExplainCheckVerdict.passed, "host allowed")
    return _row(name, ExplainCheckVerdict.not_run, "not evaluated")


def _scope_check(
    payload: ExplainRequest, canonical: NormalizedUrl | None, policy: HostPolicy
) -> ExplainCheck:
    name = ExplainCheckName.scope
    if canonical is None:
        return _row(name, ExplainCheckVerdict.not_run, "not evaluated")
    if payload.scope is None:
        return _row(name, ExplainCheckVerdict.passed, "unscoped")
    try:
        scope_url = NormalizedUrl(payload.scope, policy=policy)
        allowed = scope_allows(scope_url, canonical)
    except ValueError:
        allowed = False
    if allowed:
        return _row(name, ExplainCheckVerdict.passed, "in scope")
    return _row(name, ExplainCheckVerdict.refused, "out of scope")


def _robots_check(payload: ExplainRequest, verdict: AdmitResponse) -> ExplainCheck:
    name = ExplainCheckName.robots
    state = verdict.check_states["robots"]
    io_ran = payload.check_robots and state != "not_run"
    if state == "pass":
        return _row(name, ExplainCheckVerdict.passed, "allowed by robots.txt", io=True)
    if state.startswith("refused:"):
        return _row(name, ExplainCheckVerdict.refused, state.removeprefix("refused:"), io=True)
    detail = "not checked (check_robots=false)" if not payload.check_robots else "not evaluated"
    return _row(name, ExplainCheckVerdict.not_run, detail, io=io_ran)


def _capacity_check(payload: ExplainRequest) -> ExplainCheck:
    name = ExplainCheckName.capacity
    remaining = remaining_page_capacity(payload.occupied_pages, payload.max_pages)
    if remaining is None:
        return _row(name, ExplainCheckVerdict.passed, "unbounded")
    if remaining <= 0:
        return _row(name, ExplainCheckVerdict.refused, "page capacity exhausted")
    return _row(name, ExplainCheckVerdict.passed, f"{remaining} pages remaining")


def _forecast(checks: dict[ExplainCheckName, ExplainCheck]) -> StrategyForecast:
    def allow_or(name: ExplainCheckName) -> ForecastVerdict:
        verdict = checks[name].verdict
        if verdict is ExplainCheckVerdict.passed:
            return ForecastVerdict.allow
        if verdict is ExplainCheckVerdict.refused:
            return ForecastVerdict.refuse
        if verdict is ExplainCheckVerdict.unknown:
            return ForecastVerdict.unknown
        return ForecastVerdict.not_run

    robots_verdict = checks[ExplainCheckName.robots].verdict
    robots = (
        ForecastVerdict.allow
        if robots_verdict is ExplainCheckVerdict.passed
        else ForecastVerdict.refuse
        if robots_verdict is ExplainCheckVerdict.refused
        else ForecastVerdict.unknown
    )
    return StrategyForecast(
        url_admission=allow_or(ExplainCheckName.url_admission),
        host_policy=allow_or(ExplainCheckName.host_policy),
        scope=allow_or(ExplainCheckName.scope),
        robots=robots,
        capacity=allow_or(ExplainCheckName.capacity),
        dedupe=ForecastVerdict.unknown,
    )


def _refusal_for(
    verdict: AdmitResponse,
    checks: dict[ExplainCheckName, ExplainCheck],
) -> ExplainRefusal | None:
    for name in (
        ExplainCheckName.url_admission,
        ExplainCheckName.host_policy,
        ExplainCheckName.scope,
        ExplainCheckName.robots,
        ExplainCheckName.capacity,
    ):
        if checks[name].verdict is not ExplainCheckVerdict.refused:
            continue
        if name is ExplainCheckName.scope:
            classification: AdmitReason | ExplainExtraRefusal = ExplainExtraRefusal.scope_disallowed
        elif name is ExplainCheckName.capacity:
            classification = ExplainExtraRefusal.capacity_exceeded
            return ExplainRefusal(classification=classification, retryable=True)
        else:
            classification = cast("AdmitReason", verdict.classification)
        return ExplainRefusal(
            classification=classification,
            retryable=is_transient_classification(str(classification)),
        )
    return None


async def explain_url(
    payload: ExplainRequest,
    *,
    settings: CrawlerSettings | None,
    load_robots: _RobotsLoader | None = None,
) -> ExplainResponse:
    """Explain one prospective URL through the same verdict seam admit_url uses."""
    admit_payload = AdmitRequest(url=payload.url, check_robots=payload.check_robots)
    verdict = await admit_url(admit_payload, settings=settings, load_robots=load_robots)
    policy = HostPolicy.from_settings(settings)
    canonical = verdict.canonical_url
    check_rows = [
        _state_check(ExplainCheckName.url_admission, verdict.check_states["url"], "url admitted"),
        _host_policy_check(verdict),
        _scope_check(payload, canonical, policy),
        _robots_check(payload, verdict),
        _capacity_check(payload),
        _row(
            ExplainCheckName.dedupe,
            ExplainCheckVerdict.unknown,
            "unknown at query time (caller-owned frontier)",
        ),
    ]
    by_name = {row.check: row for row in check_rows}
    refusal = _refusal_for(verdict, by_name)
    return ExplainResponse(
        url=payload.url,
        canonical_url=None if canonical is None else str(canonical),
        would_fetch=refusal is None,
        refusal=refusal,
        checks=check_rows,
        strategy_forecast=_forecast(by_name),
    )


__all__ = ["admit_url", "explain_url", "known_reasons"]
