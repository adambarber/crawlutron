"""The one admission-verdict seam: shared by admit_endpoint and explain_router."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, cast

from crawlutron.admission.admission_links import remaining_page_capacity
from crawlutron.models.admit_request import AdmitRequest
from crawlutron.models.admit_response import (
    AdmitCheckState,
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


class _OutcomeKind(Enum):
    """Whether one admission check ran and passed, refused, or did not run."""

    not_run = auto()
    passed = auto()
    refused = auto()


@dataclass(frozen=True)
class _Outcome:
    """Typed outcome of one admission check; wire strings are built once at the edge."""

    kind: _OutcomeKind = _OutcomeKind.not_run
    reason: AdmitReason | None = None

    @property
    def wire_state(self) -> AdmitCheckState:
        if self.kind is _OutcomeKind.passed:
            return "pass"
        if self.kind is _OutcomeKind.refused:
            return f"refused:{self.reason}"
        return "not_run"


def _passed() -> _Outcome:
    return _Outcome(_OutcomeKind.passed)


def _refused(reason: AdmitReason) -> _Outcome:
    return _Outcome(_OutcomeKind.refused, reason)


def _outcomes() -> dict[str, _Outcome]:
    return {key: _Outcome() for key in _CHECK_KEYS}


def _reason(reason: str) -> AdmitReason:
    return _REASON_TABLE[reason]


def _loader_for(load_robots: _RobotsLoader | None) -> _RobotsLoader:
    return load_robots_rules if load_robots is None else load_robots


def known_reasons() -> frozenset[str]:
    """The closed refusal vocabulary this core reports."""
    return frozenset(_REASON_TABLE)


def _slot_for(reason: str | None) -> str:
    """Which check a constructor refusal belongs to."""
    if reason in _URL_CHECK_REASONS:
        return "url"
    if reason == "host_denied" or reason == "host_not_allowed":
        return "host_policy"
    return "egress"


def _response_from(
    outcomes: dict[str, _Outcome],
    *,
    canonical: NormalizedUrl | None,
    robots_truncated: bool | None = None,
) -> AdmitResponse:
    """The breakdown IS the verdict: the first refused check names the outcome."""
    checks = {
        key: outcome.reason if outcome.kind is _OutcomeKind.refused else None
        for key, outcome in outcomes.items()
    }
    first = next(
        (outcome.reason for outcome in outcomes.values() if outcome.kind is _OutcomeKind.refused),
        None,
    )
    return AdmitResponse(
        admitted=first is None,
        classification=first,
        canonical_url=canonical,
        checks=checks,
        check_states={key: outcome.wire_state for key, outcome in outcomes.items()},
        robots_truncated=robots_truncated,
    )


def _host_egress_outcomes(normalized: NormalizedUrl, *, policy: HostPolicy) -> tuple[_Outcome, _Outcome]:
    """The host-policy and egress arms, in the constructor's own order."""
    policy_reason = host_policy_reason(normalized.host, policy=policy)
    host_outcome = _passed() if policy_reason is None else _refused(_reason(policy_reason))
    egress_reason = host_egress_reason(normalized.host)
    egress_outcome = _passed() if egress_reason is None else _refused(_reason(egress_reason))
    return host_outcome, egress_outcome


async def _judge(
    payload: AdmitRequest,
    *,
    settings: CrawlerSettings | None,
    policy: HostPolicy,
    load_robots: _RobotsLoader | None = None,
    robot_check: bool | None = None,
) -> tuple[AdmitResponse, dict[str, _Outcome]]:
    """Judge one URL once, returning both the wire response and typed check outcomes."""
    check_robots = payload.check_robots if robot_check is None else robot_check
    normalized, raw_reason = admit_with_reason(payload.url, policy=policy)
    outcomes = _outcomes()
    if normalized is None:
        reason = _reason(raw_reason or "invalid_url")
        slot = _slot_for(reason)
        refused = _CHECK_KEYS.index(slot)
        for key in _CHECK_KEYS[:refused]:
            outcomes[key] = _passed()
        outcomes[slot] = _refused(reason)
        return _response_from(outcomes, canonical=None), outcomes
    outcomes["url"] = _passed()
    outcomes["host_policy"], outcomes["egress"] = _host_egress_outcomes(normalized, policy=policy)
    if not check_robots or any(outcome.kind is _OutcomeKind.refused for outcome in outcomes.values()):
        return _response_from(outcomes, canonical=normalized), outcomes
    loader = _loader_for(load_robots)
    timeout_seconds = int(getattr(settings, "default_timeout_seconds", DEFAULT_HTTP_TIMEOUT_SECONDS))
    rules = await loader(normalized, default_http_fetcher, timeout_seconds, policy=policy)
    outcomes["robots"] = (
        _passed() if robots_allows(normalized, rules.rules) else _refused(_reason("robots_disallowed"))
    )
    return _response_from(outcomes, canonical=normalized, robots_truncated=rules.truncated), outcomes


async def admit_url(
    payload: AdmitRequest,
    *,
    settings: CrawlerSettings | None,
    load_robots: _RobotsLoader | None = None,
) -> AdmitResponse:
    """Judge one URL and surface the constructor's own reason as data."""
    policy = HostPolicy.from_settings(settings)
    response, _outcomes = await _judge(payload, settings=settings, policy=policy, load_robots=load_robots)
    return response


def _row(
    name: ExplainCheckName,
    verdict: ExplainCheckVerdict,
    detail: str,
    *,
    io: bool = False,
) -> ExplainCheck:
    """The one ExplainCheck constructor every check row goes through."""
    return ExplainCheck(check=name, verdict=verdict, detail=detail, io=io)


def _outcome_check(name: ExplainCheckName, outcome: _Outcome, detail_pass: str) -> ExplainCheck:
    if outcome.kind is _OutcomeKind.passed:
        return _row(name, ExplainCheckVerdict.passed, detail_pass)
    if outcome.kind is _OutcomeKind.refused:
        return _row(name, ExplainCheckVerdict.refused, str(outcome.reason))
    return _row(name, ExplainCheckVerdict.not_run, "not evaluated")


def _host_policy_check(outcomes: dict[str, _Outcome]) -> ExplainCheck:
    name = ExplainCheckName.host_policy
    for key in ("host_policy", "egress"):
        outcome = outcomes[key]
        if outcome.kind is _OutcomeKind.refused:
            return _row(name, ExplainCheckVerdict.refused, str(outcome.reason))
    if all(outcomes[key].kind is _OutcomeKind.passed for key in ("host_policy", "egress")):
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


def _robots_check(payload: ExplainRequest, outcome: _Outcome) -> ExplainCheck:
    name = ExplainCheckName.robots
    io_ran = payload.check_robots and outcome.kind is not _OutcomeKind.not_run
    if outcome.kind is _OutcomeKind.passed:
        return _row(name, ExplainCheckVerdict.passed, "allowed by robots.txt", io=True)
    if outcome.kind is _OutcomeKind.refused:
        return _row(name, ExplainCheckVerdict.refused, str(outcome.reason), io=True)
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
) -> ExplainResponse:
    """Explain one prospective URL through the same verdict seam admit_url uses."""
    admit_payload = AdmitRequest(url=payload.url, check_robots=payload.check_robots)
    policy = HostPolicy.from_settings(settings)
    verdict, outcomes = await _judge(admit_payload, settings=settings, policy=policy)
    canonical = verdict.canonical_url
    check_rows = [
        _outcome_check(ExplainCheckName.url_admission, outcomes["url"], "url admitted"),
        _host_policy_check(outcomes),
        _scope_check(payload, canonical, policy),
        _robots_check(payload, outcomes["robots"]),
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
