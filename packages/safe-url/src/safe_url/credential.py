"""The one credential predicate over both forms of a URL identity."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote_plus

from safe_url._url_syntax import (
    Authority,
    ParsedReference,
    RefusedReference,
    UnparseableReason,
    _fields,
    decode_states,
    parse_reference,
    run_hostport_trouble,
)
from safe_url.redaction_outcome import (
    CredentialFinding,
    MaskReason,
    UnparseableFinding,
    UrlPart,
    redacted_marker,
)
from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.url_identity import (
    CandidateLocation,
    CanonicalReference,
    IdentityForm,
    PairCandidate,
    UrlIdentity,
)

__all__ = ["finding"]

_CLEAN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-[]")


def _refusal_reason(reason: UnparseableReason) -> MaskReason:
    """The projection reason for one typed lexical refusal."""
    if reason is UnparseableReason.CONTROL_BEARING:
        return MaskReason.CONTROL
    if reason is UnparseableReason.NOT_A_REFERENCE:
        return MaskReason.NOT_A_REFERENCE
    return MaskReason.MALFORMED


def _clean(name: str) -> bool:
    return name.isascii() and set(name) <= _CLEAN_CHARS


def _colon_before_at(text: str) -> bool:
    at = text.rfind("@")
    return at >= 0 and ":" in text[:at]


def _location_for(part: UrlPart) -> CandidateLocation:
    if part is UrlPart.AUTHORITY:
        return CandidateLocation.AUTHORITY
    if part is UrlPart.PATH:
        return CandidateLocation.PATH
    if part is UrlPart.QUERY:
        return CandidateLocation.QUERY
    return CandidateLocation.FRAGMENT


def _scan_fields(
    text: str,
    part: UrlPart,
    sink: NameSink,
    *,
    raw_state: bool,
    valueless: bool,
    decoded_present: bool = False,
    form: IdentityForm = IdentityForm.WRITTEN,
    location: CandidateLocation | None = None,
) -> CredentialFinding | None:
    """Scan one field text without pre-splitting names on punctuation before opinion."""
    if _colon_before_at(text):
        return CredentialFinding(part, None)
    place = location or _location_for(part)
    for piece in _fields(text):
        if not piece:
            continue
        names = piece.split("=")
        if len(names) > 1:
            for index, name in enumerate(names[:-1]):
                if raw_state and decoded_present and index > 0:
                    continue
                candidate = PairCandidate(part, form, name, "=".join(names[index + 1 :]), place)
                if not _opinion(candidate.name, sink=sink):
                    continue
                clean = raw_state and index == 0 and _clean(candidate.name)
                return CredentialFinding(part, candidate.name if clean else None)
        elif valueless:
            candidate = PairCandidate(part, form, piece, None, place)
            if not _opinion(candidate.name, sink=sink):
                continue
            if raw_state and _clean(candidate.name) and not any(mark in text for mark in "&;"):
                return CredentialFinding(part, candidate.name)
            return CredentialFinding(part, None)
    return None


def _scan_reference_parts(
    ref: ParsedReference,
    sink: NameSink,
    *,
    raw_state: bool,
    decoded_present: bool = False,
    form: IdentityForm = IdentityForm.WRITTEN,
) -> dict[UrlPart, CredentialFinding]:
    found: dict[UrlPart, CredentialFinding] = {}
    path_valueless = "&" in ref.path or ";" in ref.path or "=" in ref.path
    targets = (
        (UrlPart.PATH, ref.path, bool(ref.path), path_valueless),
        (UrlPart.QUERY, ref.query, ref.query is not None, True),
        (UrlPart.FRAGMENT, ref.fragment, ref.fragment is not None, True),
    )
    for part, text, present, valueless in targets:
        if not present or text is None:
            continue
        hit = _scan_fields(
            text,
            part,
            sink,
            raw_state=raw_state,
            valueless=valueless,
            decoded_present=decoded_present,
            form=form,
        )
        if hit is not None:
            found[part] = hit
    joined = _scan_joined_tail(ref, sink, raw_state=raw_state, decoded_present=decoded_present, form=form)
    if joined and not found:
        for part, hit in joined.items():
            found.setdefault(part, hit)
    return found


def _scan_joined_tail(
    ref: ParsedReference,
    sink: NameSink,
    *,
    raw_state: bool,
    decoded_present: bool,
    form: IdentityForm = IdentityForm.WRITTEN,
) -> dict[UrlPart, CredentialFinding]:
    """Scan the delimited path?query#fragment tail so names spanning delimiters cannot split."""
    if ref.query is None and ref.fragment is None:
        return {}
    tail = ref.path
    if ref.query is not None:
        tail += f"?{ref.query}"
    if ref.fragment is not None:
        tail += f"#{ref.fragment}"
    hit = _scan_fields(
        tail,
        UrlPart.QUERY,
        sink,
        raw_state=raw_state,
        valueless=True,
        decoded_present=decoded_present,
        form=form,
        location=CandidateLocation.JOINED_TAIL,
    )
    if hit is None:
        return {}
    affected: dict[UrlPart, CredentialFinding] = {}
    if ref.query is not None:
        affected[UrlPart.QUERY] = hit
    if ref.fragment is not None:
        affected[UrlPart.FRAGMENT] = hit
    if not affected:
        affected[UrlPart.PATH] = hit
    return affected


def _cross_component_part(ref: ParsedReference) -> UrlPart | None:
    components: list[tuple[UrlPart, str]] = [(UrlPart.PATH, ref.path)]
    if ref.query is not None:
        components.append((UrlPart.QUERY, ref.query))
    if ref.fragment is not None:
        components.append((UrlPart.FRAGMENT, ref.fragment))
    colon_parts: list[UrlPart] = []
    for part, text in components:
        if "@" in text and colon_parts:
            return colon_parts[0]
        if ":" in text:
            colon_parts.append(part)
    return None


def _split_signature(ref: ParsedReference) -> tuple[object, ...]:
    return (
        ref.kind,
        ref.prefix,
        ref.authority is not None,
        bool(ref.path),
        ref.path.count("/"),
        ref.path.startswith("/"),
        ref.query is not None,
        ref.fragment is not None,
    )


@dataclass(frozen=True, slots=True)
class _Inspection:
    raw: str
    reference: ParsedReference | None
    refused: RefusedReference | None
    reason: MaskReason
    finding: CredentialFinding | UnparseableFinding | None
    authority_output: str | None
    path: str
    query: str | None
    fragment: str | None
    path_masked: bool
    query_masked: bool
    fragment_masked: bool


def _unparseable(
    raw: str,
    ref: ParsedReference | RefusedReference,
    reason: MaskReason,
    finding: CredentialFinding | None = None,
) -> _Inspection:
    parsed = ref if isinstance(ref, ParsedReference) else None
    refused = ref if isinstance(ref, RefusedReference) else None
    return _Inspection(raw, parsed, refused, reason, finding, None, "", None, None, False, False, False)


def _decoded_refused_part(state: str, raw_ref: ParsedReference, sink: NameSink) -> UrlPart | None:
    if _scan_fields(state, UrlPart.QUERY, sink, raw_state=False, valueless=False) is None:
        return None
    for part, text in (
        (UrlPart.PATH, raw_ref.path),
        (UrlPart.QUERY, raw_ref.query),
        (UrlPart.FRAGMENT, raw_ref.fragment),
    ):
        if text is not None and any(mark in text for mark in "%&+"):
            return part
    return UrlPart.QUERY


def _guess_ambiguous_part(ref: ParsedReference, sink: NameSink) -> CredentialFinding | None:
    for part, text in (
        (UrlPart.PATH, ref.path),
        (UrlPart.QUERY, ref.query),
        (UrlPart.FRAGMENT, ref.fragment),
    ):
        if text is None or not any(mark in text for mark in "%&+"):
            continue
        if _scan_fields(text, part, sink, raw_state=True, valueless=True) is not None:
            return CredentialFinding(part, None)
    return None


def _precheck_inspection(
    raw: str,
    raw_ref: ParsedReference,
    converged: bool,
    sink: NameSink,
) -> _Inspection | None:
    if not converged:
        return _unparseable(raw, raw_ref, MaskReason.AMBIGUOUS_ENCODING, _guess_ambiguous_part(raw_ref, sink))
    cross = _cross_component_part(raw_ref)
    if cross is not None:
        return _unparseable(raw, raw_ref, MaskReason.CROSS_COMPONENT, CredentialFinding(cross, None))
    return None


def _merge_decoded_state(
    raw: str,
    state: str,
    raw_ref: ParsedReference,
    raw_found: dict[UrlPart, CredentialFinding],
    raw_userinfo: bool,
    raw_signature: tuple[object, ...],
    sink: NameSink,
) -> tuple[_Inspection | None, bool, bool]:
    ref = parse_reference(state, allow_bare=False)
    if isinstance(ref, RefusedReference):
        if ref.reason is UnparseableReason.MALFORMED:
            return _unparseable(raw, raw_ref, MaskReason.AMBIGUOUS_ENCODING), False, False
        part = _decoded_refused_part(state, raw_ref, sink)
        if part is not None:
            raw_found.setdefault(part, CredentialFinding(part, None))
        return None, False, False
    decoded_cross = _cross_component_part(ref)
    if decoded_cross is not None:
        return (
            _unparseable(raw, raw_ref, MaskReason.CROSS_COMPONENT, CredentialFinding(decoded_cross, None)),
            False,
            False,
        )
    decoded_found = _scan_reference_parts(ref, sink, raw_state=False)
    state_userinfo = (
        ref.authority is not None and ref.authority.userinfo not in (None, "") and not raw_userinfo
    )
    state_trouble = False
    if ref.authority is not None:
        state_trouble = run_hostport_trouble(ref.authority.raw.rpartition("@")[2], sink=sink)
    if _split_signature(ref) != raw_signature:
        if raw_found or decoded_found or state_userinfo or state_trouble or raw_userinfo:
            return _unparseable(raw, raw_ref, MaskReason.AMBIGUOUS_ENCODING), False, False
        return None, False, False
    for part in decoded_found:
        raw_found.setdefault(part, CredentialFinding(part, None))
    return None, state_userinfo, state_trouble


def _authority_projection(
    raw_auth: Authority | None,
    raw_userinfo: bool,
    introduced_userinfo: bool,
    authority_trouble: bool,
    hostport_text: str,
) -> tuple[str | None, MaskReason, CredentialFinding | None]:
    if raw_auth is None:
        return None, MaskReason.QUIET, None
    marker = redacted_marker()
    if authority_trouble:
        return marker, MaskReason.AUTHORITY_PAIR, CredentialFinding(UrlPart.AUTHORITY, None)
    if raw_userinfo:
        return (
            f"{marker}@{hostport_text}",
            MaskReason.USERINFO,
            CredentialFinding(UrlPart.AUTHORITY, None),
        )
    if introduced_userinfo:
        return marker, MaskReason.USERINFO, CredentialFinding(UrlPart.AUTHORITY, None)
    return raw_auth.raw, MaskReason.QUIET, None


def _compose_inspection(
    raw: str,
    raw_ref: ParsedReference,
    raw_found: dict[UrlPart, CredentialFinding],
    raw_auth: Authority | None,
    raw_userinfo: bool,
    introduced_userinfo: bool,
    authority_trouble: bool,
    hostport_text: str,
) -> _Inspection:
    authority_output, reason, finding = _authority_projection(
        raw_auth, raw_userinfo, introduced_userinfo, authority_trouble, hostport_text
    )
    for part, part_reason in (
        (UrlPart.PATH, MaskReason.PATH_SECRET),
        (UrlPart.QUERY, MaskReason.QUERY_SECRET),
        (UrlPart.FRAGMENT, MaskReason.FRAGMENT_SECRET),
    ):
        hit = raw_found.get(part)
        if hit is not None and reason is MaskReason.QUIET:
            reason = part_reason
            finding = hit
    return _Inspection(
        raw,
        raw_ref,
        None,
        reason,
        finding,
        authority_output,
        raw_ref.path,
        raw_ref.query,
        raw_ref.fragment,
        UrlPart.PATH in raw_found,
        UrlPart.QUERY in raw_found,
        UrlPart.FRAGMENT in raw_found,
    )


def _canonical_found(
    canonical: CanonicalReference | None, raw: str, sink: NameSink
) -> dict[UrlPart, CredentialFinding]:
    if canonical is None or canonical.raw == raw:
        return {}
    parsed = parse_reference(canonical.raw, allow_bare=False)
    if isinstance(parsed, RefusedReference):
        return {}
    found: dict[UrlPart, CredentialFinding] = {}
    path_valueless = "&" in parsed.path or ";" in parsed.path or "=" in parsed.path
    for part, text, present, valueless in (
        (UrlPart.PATH, parsed.path, bool(parsed.path), path_valueless),
        (
            UrlPart.QUERY,
            None if parsed.query is None else unquote_plus(parsed.query),
            parsed.query is not None,
            True,
        ),
        (UrlPart.FRAGMENT, parsed.fragment, parsed.fragment is not None, True),
    ):
        if not present or text is None:
            continue
        hit = _scan_fields(
            text,
            part,
            sink,
            raw_state=True,
            valueless=valueless,
            form=IdentityForm.CANONICAL,
        )
        if hit is not None:
            found[part] = hit
    if parsed.authority is not None:
        hostport = parsed.authority.raw.rpartition("@")[2]
        if run_hostport_trouble(hostport, sink=sink):
            found.setdefault(UrlPart.AUTHORITY, CredentialFinding(UrlPart.AUTHORITY, None))
    return found


def _inspect_identity(identity: UrlIdentity, sink: NameSink) -> _Inspection:
    raw = identity.raw
    raw_ref = identity.written.parsed
    if isinstance(raw_ref, RefusedReference):
        return _unparseable(raw, raw_ref, _refusal_reason(raw_ref.reason))
    states, converged = decode_states(raw)
    raw_found = _scan_reference_parts(raw_ref, sink, raw_state=True, decoded_present=len(states) > 1)
    for part, hit in _canonical_found(identity.canonical, raw, sink).items():
        raw_found.setdefault(part, hit)
    rejected = _precheck_inspection(raw, raw_ref, converged, sink)
    if rejected is not None:
        return rejected
    raw_auth = raw_ref.authority
    raw_userinfo = raw_auth is not None and raw_auth.userinfo not in (None, "")
    hostport_text = "" if raw_auth is None else raw_auth.raw.rpartition("@")[2]
    authority_trouble = raw_auth is not None and run_hostport_trouble(hostport_text, sink=sink)
    introduced_userinfo = False
    raw_signature = _split_signature(raw_ref)
    for state in states[1:]:
        rejected, state_userinfo, state_trouble = _merge_decoded_state(
            raw, state, raw_ref, raw_found, raw_userinfo, raw_signature, sink
        )
        if rejected is not None:
            return rejected
        introduced_userinfo = introduced_userinfo or state_userinfo
        authority_trouble = authority_trouble or state_trouble
    return _compose_inspection(
        raw,
        raw_ref,
        raw_found,
        raw_auth,
        raw_userinfo,
        introduced_userinfo,
        authority_trouble,
        hostport_text,
    )


def _whole_text_finding(text: str, part: UrlPart, sink: NameSink) -> CredentialFinding | None:
    states, converged = decode_states(text)
    if not converged:
        return CredentialFinding(part, None)
    for raw_state, state in enumerate(states):
        hit = _scan_fields(
            state,
            part,
            sink,
            raw_state=raw_state == 0,
            valueless=True,
            decoded_present=len(states) > 1,
            location=CandidateLocation.WHOLE_TEXT,
        )
        if hit is not None:
            return hit if raw_state == 0 else CredentialFinding(part, None)
    return None


def finding(
    identity: UrlIdentity,
    *,
    sink: NameSink = NameSink.LOG,
) -> CredentialFinding | UnparseableFinding | None:
    """The first typed finding in either identity form, or None when quiet."""
    inspection = _inspect_identity(identity, sink)
    if inspection.refused is not None:
        if inspection.refused.reason is UnparseableReason.NOT_A_REFERENCE:
            hit = _whole_text_finding(identity.raw, UrlPart.QUERY, sink)
            if hit is not None:
                return hit
        return UnparseableFinding(inspection.refused.reason)
    if isinstance(inspection.finding, UnparseableFinding):
        return inspection.finding
    if inspection.reason in {MaskReason.CROSS_COMPONENT, MaskReason.AMBIGUOUS_ENCODING}:
        return inspection.finding or CredentialFinding(UrlPart.QUERY, None)
    return inspection.finding
