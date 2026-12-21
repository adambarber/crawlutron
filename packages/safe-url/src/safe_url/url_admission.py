"""One admission chokepoint for URL fields: identity finding then credential-agnostic normalization."""

from __future__ import annotations

from dataclasses import dataclass

from safe_url._url_syntax import UnparseableReason
from safe_url.credential import finding as identity_finding
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.redaction_outcome import CredentialFinding, UnparseableFinding
from safe_url.secret_name_opinion import NameSink
from safe_url.url_identity import UrlIdentity

__all__ = [
    "Accepted",
    "AdmissionOutcome",
    "FindingRefusal",
    "LiteralRefusal",
    "admission_refusal_message",
    "admit_checked_url",
]


@dataclass(frozen=True, slots=True)
class Accepted:
    """An admitted URL that passed the identity finding and normalized admission."""

    url: NormalizedUrl


@dataclass(frozen=True, slots=True)
class FindingRefusal:
    """An identity finding refused admission."""

    finding: CredentialFinding | UnparseableFinding


@dataclass(frozen=True, slots=True)
class LiteralRefusal:
    """A NormalizedUrl refusal literal, retained for the calling door."""

    reason: str


AdmissionOutcome = Accepted | FindingRefusal | LiteralRefusal


def _unparseable_message(subject: str, reason: UnparseableReason) -> str:
    if reason is UnparseableReason.CONTROL_BEARING:
        return f"{subject} carries whitespace or control characters and is refused"
    if reason is UnparseableReason.NOT_A_REFERENCE:
        return f"{subject} is not a valid URL and is refused"
    return f"{subject} is malformed and is refused"


def admission_refusal_message(
    subject: str,
    finding: CredentialFinding | UnparseableFinding,
    *,
    detail: str | None = None,
) -> str:
    """Render one typed refusal with the shared wording; never echoes the raw value."""
    if isinstance(finding, UnparseableFinding):
        base = _unparseable_message(subject, finding.reason)
    else:
        base = (
            f"{subject} {finding.part.label} {finding.shown()!r} carries credential-shaped vocabulary"
            " and is refused"
        )
    return base if detail is None else f"{base}; {detail}"


def admit_checked_url(raw: str, *, policy: HostPolicy, sink: NameSink = NameSink.LOG) -> AdmissionOutcome:
    """Run the identity finding, then credential-agnostic normalized admission."""
    identity = UrlIdentity.of(raw)
    finding = identity_finding(identity, sink=sink)
    try:
        normalized = NormalizedUrl(raw, policy=policy)
    except ValueError as error:
        return LiteralRefusal(str(error))
    if finding is not None:
        return FindingRefusal(finding)
    return Accepted(normalized)
