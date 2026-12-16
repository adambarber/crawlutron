"""The construction-time taxonomy check, inherited rather than re-spelled: a
result dataclass added tomorrow would otherwise validate nothing. Subclasses
adding ``__post_init__`` must call ``super().__post_init__()``.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from types import UnionType
from typing import Union, get_args, get_origin, get_type_hints

from crawlutron.models.taxonomy import (
    Classification,
    CrawlError,
    CrawlStrategyName,
    literal_members,
)
from crawlutron.vocabulary.taxonomy import ResultStatus, status_agrees_with_classification

# Kept next to the Literal definitions because the check and the types must move together,
# and public because the taxonomy gate reads it rather than re-deriving a second copy.
LITERAL_FIELDS = {
    "status": set(literal_members(ResultStatus)),
    "classification": set(literal_members(Classification)),
    "selected_strategy": set(literal_members(CrawlStrategyName)),
    "strategy": set(literal_members(CrawlStrategyName)),
    "error": set(literal_members(CrawlError)),
}


def _admits_none(annotation: object) -> bool:
    """Whether a resolved annotation union includes None."""
    if annotation is type(None):
        return True
    if get_origin(annotation) in (Union, UnionType):
        return any(_admits_none(arg) for arg in get_args(annotation))
    return False


def _field_values(obj: object) -> dict[str, object]:
    """Read every dataclass field via getattr, so slotted instances work too."""
    if not is_dataclass(obj) or isinstance(obj, type):
        raise TypeError(f"{type(obj).__name__} is not a dataclass instance")
    return {field.name: getattr(obj, field.name) for field in fields(obj)}


def check_literal_fields(obj: object) -> None:
    """Reject a non-member value on any Literal field of a result dataclass --
    the construction-time chokepoint, so a result built anywhere cannot carry an
    out-of-taxonomy value; provenance stays with the AST detector.
    """
    values = _field_values(obj)
    hints = get_type_hints(type(obj))
    for name, allowed in LITERAL_FIELDS.items():
        if name not in values:
            continue
        value = values[name]
        if value is None and _admits_none(hints.get(name)):
            continue
        if value not in allowed:
            raise ValueError(
                f"{type(obj).__name__}.{name}={value!r} is not a member of its "
                f"declared Literal ({len(allowed)} allowed)"
            )


def check_taxonomy_agreement(obj: object) -> None:
    """Reject a ``(status, classification)`` pair the taxonomy does not allow --
    the per-field check alone would accept a real member beside a disagreeing
    classification. Raising makes the disagreeing pair unrepresentable.
    """
    values = _field_values(obj)
    classification = values.get("classification")
    status = values.get("status")
    if not isinstance(classification, str) or not isinstance(status, str):
        return
    if not status_agrees_with_classification(classification, status):
        raise ValueError(
            f"{type(obj).__name__}: status {status!r} disagrees with the taxonomy status for "
            f"classification {classification!r}"
        )


class LiteralChecked:
    """Base for a dataclass whose fields carry taxonomy ``Literal`` annotations."""

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        own_post_init = cls.__dict__.get("__post_init__")
        if own_post_init is None:
            return

        def _belted(self: LiteralChecked, _own=own_post_init) -> None:
            _own(self)
            check_literal_fields(self)
            check_taxonomy_agreement(self)

        type.__setattr__(cls, "__post_init__", _belted)

    def __post_init__(self) -> None:
        check_literal_fields(self)
        check_taxonomy_agreement(self)
