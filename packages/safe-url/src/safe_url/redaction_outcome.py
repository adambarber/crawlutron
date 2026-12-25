"""Typed outcomes of the URL redaction chokepoint: parts, candidates, projections."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto

from safe_url._url_syntax import UnparseableReason
from safe_url.text_delimiters import Separator

__all__ = [
    "CredentialFinding",
    "MaskReason",
    "MaskedProjection",
    "QuietProjection",
    "RefusedProjection",
    "UnparseableFinding",
    "UrlPart",
    "UrlProjection",
    "contains_redacted_marker",
    "redacted_marker",
]

_REDACTED = "[REDACTED]"


def redacted_marker() -> str:
    """The one output-only mask literal."""
    return _REDACTED


class UrlPart(StrEnum):
    """The URL component that yielded a secret finding."""

    AUTHORITY = "authority"
    PATH = "path"
    QUERY = "query"
    FRAGMENT = "fragment"

    @property
    def label(self) -> str:
        """The external wording of this component in a refusal message."""
        if self is UrlPart.AUTHORITY:
            return "authority"
        if self is UrlPart.PATH:
            return "path"
        if self is UrlPart.QUERY:
            return "query parameter"
        return "fragment"


class MaskReason(StrEnum):
    """Why a projection is quiet, masked, or refused; never from rendered text."""

    QUIET = auto()
    USERINFO = auto()
    AUTHORITY_PAIR = auto()
    PATH_SECRET = auto()
    QUERY_SECRET = auto()
    FRAGMENT_SECRET = auto()
    CROSS_COMPONENT = auto()
    AMBIGUOUS_ENCODING = auto()
    MALFORMED = auto()
    NOT_A_REFERENCE = auto()
    CONTROL = auto()


_UNPARSEABLE_REASONS = frozenset(
    {
        MaskReason.CROSS_COMPONENT,
        MaskReason.AMBIGUOUS_ENCODING,
        MaskReason.MALFORMED,
        MaskReason.NOT_A_REFERENCE,
        MaskReason.CONTROL,
    }
)


@dataclass(frozen=True, slots=True)
class CredentialFinding:
    """One secret-named field: its component and clean candidate name, or mask marker."""

    part: UrlPart
    name: str | None

    def shown(self) -> str:
        """The name a refusal may echo, or the marker when the candidate is ambiguous."""
        if self.name is not None:
            return self.name
        return redacted_marker()


@dataclass(frozen=True, slots=True)
class UnparseableFinding:
    """A written value the parser refused, carrying the typed refusal reason."""

    reason: UnparseableReason


class _ProjectionState:
    """Shared typed predicates for every projection outcome."""

    reason: MaskReason

    @property
    def is_quiet(self) -> bool:
        return self.reason is MaskReason.QUIET

    @property
    def is_unparseable(self) -> bool:
        return self.reason in _UNPARSEABLE_REASONS

    @property
    def masked(self) -> bool:
        return self.reason is not MaskReason.QUIET

    open_pair: Separator | None


@dataclass(frozen=True, slots=True)
class QuietProjection(_ProjectionState):
    """A quiet projection whose text is byte-identical to the input."""

    text: str
    finding: CredentialFinding | None = None
    reason: MaskReason = MaskReason.QUIET
    open_pair: Separator | None = None


@dataclass(frozen=True, slots=True)
class MaskedProjection(_ProjectionState):
    """A parsed URL whose one or more components were masked whole."""

    text: str
    reason: MaskReason
    finding: CredentialFinding | None = None
    open_pair: Separator | None = None


@dataclass(frozen=True, slots=True)
class RefusedProjection(_ProjectionState):
    """A URL the lexical decision table refused; rendered as the fail-closed text."""

    text: str
    reason: MaskReason
    finding: CredentialFinding | UnparseableFinding | None = None
    open_pair: Separator | None = None


UrlProjection = QuietProjection | MaskedProjection | RefusedProjection


def contains_redacted_marker(value: str) -> bool:
    """The named predicate for the stored-credential marker sentinel check."""
    return redacted_marker() in value
