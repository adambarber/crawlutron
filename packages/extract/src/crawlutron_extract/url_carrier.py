"""URLs as caller-visible carriers: classify raw first, resolve only quiet raw."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from safe_url import HostPolicy, NormalizedUrl, admit_or_none
from safe_url._url_syntax import ReferenceKind, RefusedReference, parse_reference
from safe_url.redaction_outcome import (
    CredentialFinding,
    MaskedProjection,
    QuietProjection,
    RefusedProjection,
    UrlProjection,
)
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import project_url, redacted_marker

#: URL-named attributes the package reads as carriers: href (links, meta, schema
#: LINK), src (markdown images, frames), action (forms).
URL_ATTRIBUTES = frozenset({"href", "src", "action"})

#: Document-valued attributes: srcdoc carries a sub-document, not a URL.
DOCUMENT_ATTRIBUTES = frozenset({"srcdoc"})


class LinkRefusal(StrEnum):
    """Why caller-visible link admission refused one raw href."""

    UNPARSEABLE_RAW = "unparseable_raw"
    NOT_ADMISSIBLE = "not_admissible"
    CANONICAL_NOT_ADMISSIBLE = "canonical_not_admissible"


@dataclass(frozen=True, slots=True)
class LinkAdmission:
    """One discovered link admission: either the visible URL or its typed refusal."""

    url: NormalizedUrl | None
    refusal: LinkRefusal | None


@dataclass(frozen=True, slots=True)
class ReferenceOutcome:
    """One raw-first reference projection carrying its resolved URL and host facts."""

    text: str
    resolved: NormalizedUrl | None
    host: str
    is_same_host: bool
    refusal: LinkRefusal | None


def _encode_controls(text: str) -> str:
    """Percent-encode C0/DEL so an attribute value cannot break a markdown line."""
    return "".join(f"%{ord(char):02X}" if ord(char) < 32 or ord(char) == 127 else char for char in text)


def _projection_finding(projection: UrlProjection) -> CredentialFinding | None:
    finding = projection.finding
    return finding if isinstance(finding, CredentialFinding) else None


def _relative_projection(raw: str, *, keep_fragment: bool) -> UrlProjection:
    """One raw relative-or-absolute projection with a prefixed fallback for bare refs."""
    projection = project_url(raw, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE)
    if not projection.is_unparseable:
        return projection
    if raw.startswith(("/", ".", "?", "#")) or "://" in raw or raw.startswith("//"):
        return projection
    prefixed = project_url("/" + raw, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE)
    if not prefixed.is_unparseable:
        text = prefixed.text[1:] if prefixed.text.startswith("/") else prefixed.text
        if prefixed.is_quiet:
            return QuietProjection(text)
        return MaskedProjection(text, prefixed.reason, _projection_finding(prefixed))
    return prefixed


def _raw_text_projection(raw: str, *, keep_fragment: bool, marker_on_refusal: bool) -> UrlProjection:
    """Classify one raw reference before any resolution; returns a typed projection."""
    encoded = _encode_controls(raw)
    if not encoded:
        return QuietProjection("")
    parsed = parse_reference(encoded, allow_bare=True)
    if isinstance(parsed, RefusedReference):
        projection = project_url(encoded, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE)
    else:
        projection = _relative_projection(encoded, keep_fragment=keep_fragment)
    if projection.is_unparseable and marker_on_refusal:
        return RefusedProjection(redacted_marker(), projection.reason, projection.finding)
    return projection


def project_reference(
    raw: str,
    *,
    base: NormalizedUrl | None = None,
    policy: HostPolicy | None = None,
    keep_fragment: bool = True,
    marker_on_refusal: bool = True,
) -> ReferenceOutcome:
    """Classify raw first; resolve or admit only quiet raw references."""
    encoded = _encode_controls(raw)
    parsed = parse_reference(encoded, allow_bare=True)
    raw_projection = _raw_text_projection(
        raw, keep_fragment=keep_fragment, marker_on_refusal=marker_on_refusal
    )
    if isinstance(parsed, RefusedReference):
        refusal = LinkRefusal.UNPARSEABLE_RAW if marker_on_refusal else None
        return ReferenceOutcome(raw_projection.text, None, "", False, refusal)
    if raw_projection.is_unparseable:
        refusal = LinkRefusal.UNPARSEABLE_RAW if marker_on_refusal else None
        return ReferenceOutcome(raw_projection.text, None, "", False, refusal)
    if raw_projection.masked:
        refusal = LinkRefusal.NOT_ADMISSIBLE if policy is not None or base is not None else None
        return ReferenceOutcome(raw_projection.text, None, "", False, refusal)
    resolved: NormalizedUrl | None = None
    if base is not None:
        resolved = base.resolve(encoded)
    elif policy is not None:
        resolved = admit_or_none(encoded, policy=policy)
    if resolved is not None and policy is not None and resolved.policy != policy:
        resolved = admit_or_none(resolved.raw, policy=policy)
    if resolved is None:
        if base is None and policy is None:
            return ReferenceOutcome(raw_projection.text, None, "", False, None)
        return ReferenceOutcome(raw_projection.text, None, "", False, LinkRefusal.NOT_ADMISSIBLE)
    resolved_projection = project_url(resolved.raw, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE)
    if resolved_projection.masked or resolved_projection.is_unparseable:
        return ReferenceOutcome(
            resolved_projection.text,
            None,
            "",
            False,
            LinkRefusal.CANONICAL_NOT_ADMISSIBLE if policy is not None else None,
        )
    relative = parsed.kind is not ReferenceKind.ABSOLUTE
    text = resolved_projection.text if relative else raw_projection.text
    host = resolved.host
    is_same_host = bool(base is not None and resolved.host == base.host)
    return ReferenceOutcome(text, resolved, host, is_same_host, None)


def caller_visible_url(raw: str, *, keep_fragment: bool = True) -> str:
    """Encode controls, then mask components whole, preserving host and distinct paths."""
    return project_reference(raw, keep_fragment=keep_fragment).text


def caller_visible_text(raw: str) -> str:
    """Caller-visible attribute text that is not a URL: only its controls are encoded."""
    return _encode_controls(raw)


def caller_visible_normalized(url: NormalizedUrl, *, policy: HostPolicy) -> NormalizedUrl | None:
    """The same URL as a caller may see it, or None when the raw form is not quiet."""
    outcome = project_reference(url.raw, keep_fragment=True)
    if outcome.refusal is None and outcome.text == url.raw:
        return url
    if outcome.refusal is not None or outcome.resolved is None:
        return None
    return admit_or_none(outcome.text, policy=policy)


def admit_caller_visible_link(
    raw_href: str, base: NormalizedUrl | None, policy: HostPolicy | None
) -> LinkAdmission:
    """Admit one raw link href and classify raw first, with a typed refusal cause."""
    outcome = project_reference(
        raw_href, base=base, policy=policy, keep_fragment=True, marker_on_refusal=True
    )
    if outcome.refusal is not None or outcome.resolved is None:
        refusal = outcome.refusal or LinkRefusal.NOT_ADMISSIBLE
        return LinkAdmission(None, refusal)
    return LinkAdmission(outcome.resolved, None)


def caller_visible_metadata_url(raw_value: str, *, base_url: NormalizedUrl | None) -> str:
    """Project one metadata URL: classify raw first, resolve only quiet raw values."""
    outcome = project_reference(
        raw_value,
        base=base_url,
        keep_fragment=True,
        marker_on_refusal=False,
    )
    return outcome.text
