"""Bounded per-crawl policy audit manifest: the rule-level decisions the ladder made."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from crawlutron.vocabulary.limits import MAX_DISCOVERED_LINKS
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_url

__all__ = [
    "MAX_DECISIONS",
    "PolicyDecision",
    "PolicyDecisionLog",
    "PolicyManifest",
    "PolicyRule",
    "rule_for_refusal",
]

# The manifest never holds more decisions than the crawler's own discovered-link ceiling.
MAX_DECISIONS = MAX_DISCOVERED_LINKS


class PolicyRule(StrEnum):
    """Closed rule vocabulary: policy-key paths, scope and admission ladder rules."""

    ADMISSION_STALLED = "admission.stalled"
    EVIDENCE_INCOMPLETE = "evidence_incomplete"
    HOSTS_ALLOWED = "hosts.allowed"
    HOSTS_DENIED = "hosts.denied"
    PORTS_ALLOWED = "ports.allowed"
    PORTS_DENIED = "ports.denied"
    ROBOTS_DISALLOW = "robots.disallow"
    SCOPE = "scope"


_REFUSAL_RULES: dict[str, PolicyRule] = {
    "host_denied": PolicyRule.HOSTS_DENIED,
    "host_not_allowed": PolicyRule.HOSTS_ALLOWED,
    "port_denied": PolicyRule.PORTS_DENIED,
    "port_not_allowed": PolicyRule.PORTS_ALLOWED,
}


def rule_for_refusal(reason: str | None) -> PolicyRule:
    """The rule a recorded refusal reason names, or ``evidence_incomplete`` when unmapped."""
    return _REFUSAL_RULES.get(reason or "", PolicyRule.EVIDENCE_INCOMPLETE)


class PolicyDecision(BaseModel):
    """One rule-level decision the crawl ladder made about a URL."""

    url: str = Field(description="The URL the policy decision was made about.")
    verdict: Literal["denied"] = Field(description="The decision verdict this slice records: denied.")
    rule: PolicyRule = Field(description="The closed policy rule identity that fired.")
    classification: Annotated[
        str | None, Field(description="The recorded refusal classification, when one exists.")
    ] = None

    @field_validator("url", mode="after")
    @classmethod
    def _mask_url(cls, value: str) -> str:
        """Mask secret query pairs at construction so every projection is safe."""
        return redact_url(value, keep_fragment=True, sink=NameSink.CALLER_VISIBLE)


class PolicyManifest(BaseModel):
    """The bounded policy decision manifest carried beside a crawl's results."""

    decisions: Annotated[
        list[PolicyDecision], Field(description="Retained policy decisions, in the order they were made.")
    ] = []
    decisions_truncated: Annotated[
        bool, Field(description="True when more decisions were made than the manifest retained.")
    ] = False
    decision_count: Annotated[
        int, Field(description="Total decisions made, including those dropped past the cap.")
    ] = 0


class PolicyDecisionLog:
    """In-memory accumulator for one crawl: appends bounded decisions and snapshots the manifest."""

    __slots__ = ("_count", "_decisions", "_seen", "_truncated")

    def __init__(self, *, dedupe: bool = False) -> None:
        self._decisions: list[PolicyDecision] = []
        self._count = 0
        self._truncated = False
        self._seen: set[tuple[str, str, str | None]] | None = set() if dedupe else None

    @staticmethod
    def _identity(decision: PolicyDecision) -> tuple[str, str, str | None]:
        return (decision.url, decision.rule.value, decision.classification)

    @classmethod
    def from_manifest(cls, manifest: PolicyManifest | None, *, dedupe: bool = False) -> PolicyDecisionLog:
        """Start a log carrying an earlier manifest's retained decisions and count."""
        log = cls(dedupe=dedupe)
        log.merge(manifest)
        return log

    def merge(self, manifest: PolicyManifest | None) -> None:
        """Fold another manifest's total count and retained decisions into this log."""
        if manifest is None:
            return
        self._count += max(manifest.decision_count, len(manifest.decisions))
        self._truncated = (
            self._truncated
            or manifest.decisions_truncated
            or manifest.decision_count > len(manifest.decisions)
        )
        room = MAX_DECISIONS - len(self._decisions)
        if len(manifest.decisions) > room:
            self._truncated = True
        if room > 0:
            self._decisions.extend(decision.model_copy() for decision in manifest.decisions[:room])
        if self._seen is not None:
            self._seen.update(self._identity(decision) for decision in self._decisions)

    def record(self, url: str, rule: PolicyRule, *, classification: str | None = None) -> None:
        """Record one denied decision; past the cap the count still advances."""
        decision = PolicyDecision(url=url, verdict="denied", rule=rule, classification=classification)
        identity = self._identity(decision)
        if self._seen is not None and identity in self._seen:
            return
        self._count += 1
        if len(self._decisions) >= MAX_DECISIONS:
            self._truncated = True
            return
        self._decisions.append(decision)
        if self._seen is not None:
            self._seen.add(identity)

    def denial(self, url: str, *, classification: str | None = None) -> None:
        """Record a refusal whose rule comes from the recorded reason, never a guess."""
        self.record(url, rule_for_refusal(classification), classification=classification)

    def robots_disallowed(self, url: str) -> None:
        """Record a robots.txt refusal decision for ``url``."""
        self.record(url, PolicyRule.ROBOTS_DISALLOW, classification="robots_disallowed")

    def admission_stalled(self, url: str) -> None:
        """Record an admission-stall decision for ``url``."""
        self.record(url, PolicyRule.ADMISSION_STALLED, classification="admission_stalled")

    def manifest(self) -> PolicyManifest:
        """Snapshot the retained decisions, the truncation flag and the total decision count."""
        return PolicyManifest(
            decisions=list(self._decisions),
            decisions_truncated=self._truncated,
            decision_count=self._count,
        )
