"""Typed URL projections over one identity and one credential predicate."""

from __future__ import annotations

from safe_url.credential import _inspect_identity
from safe_url.redaction_outcome import (
    CredentialFinding,
    MaskedProjection,
    MaskReason,
    QuietProjection,
    RefusedProjection,
    UrlProjection,
)
from safe_url.redaction_outcome import redacted_marker as _outcome_marker
from safe_url.secret_name_opinion import NameSink
from safe_url.url_identity import UrlIdentity

__all__ = ["project_url", "redact_url"]

_REDACTED = _outcome_marker()
_UNPARSEABLE = "<unparseable-url>"
_REFUSED_REASONS = frozenset(
    {
        MaskReason.MALFORMED,
        MaskReason.NOT_A_REFERENCE,
        MaskReason.CONTROL,
        MaskReason.CROSS_COMPONENT,
        MaskReason.AMBIGUOUS_ENCODING,
    }
)


def project_url(
    url: str,
    *,
    mask_path: bool = False,
    keep_fragment: bool = False,
    sink: NameSink = NameSink.LOG,
) -> UrlProjection:
    """The typed safe projection of ``url`` for one sink and fragment policy."""
    identity = UrlIdentity.of(url)
    inspection = _inspect_identity(identity, sink)
    if inspection.reference is None or inspection.reason in _REFUSED_REASONS:
        return RefusedProjection(_UNPARSEABLE, inspection.reason, inspection.finding)
    ref = inspection.reference
    path_masked = inspection.path_masked or (mask_path and bool(ref.path.strip("/")))
    reason = inspection.reason
    finding = inspection.finding
    if path_masked and reason is MaskReason.QUIET:
        reason = MaskReason.PATH_SECRET
    path_out = f"/{_REDACTED}" if path_masked else ref.path
    query_out = "" if ref.query is None else f"?{_REDACTED if inspection.query_masked else ref.query}"
    fragment_out = ""
    if keep_fragment and ref.fragment is not None:
        fragment_out = f"#{_REDACTED if inspection.fragment_masked else ref.fragment}"
    authority_out = "" if inspection.authority_output is None else inspection.authority_output
    text = f"{ref.prefix}{authority_out}{path_out}{query_out}{fragment_out}"
    if reason is MaskReason.QUIET:
        return QuietProjection(text, None, open_pair=inspection.open_pair)
    return MaskedProjection(
        text,
        reason,
        finding if isinstance(finding, CredentialFinding) else None,
        open_pair=inspection.open_pair,
    )


def redact_url(
    url: str,
    *,
    keep_fragment: bool = False,
    mask_path: bool = False,
    sink: NameSink = NameSink.LOG,
) -> str:
    """The safe form of ``url``: whole components masked on any secret or ambiguity."""
    return project_url(url, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink).text
