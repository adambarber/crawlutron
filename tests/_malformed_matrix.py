"""Shared malformed-percent matrix helpers for the #2435 suites."""

from __future__ import annotations

from enum import StrEnum

from safe_url.secret_name_opinion import SECRET_NAME_ROSTER

ROSTER_NAMES = tuple(sorted(SECRET_NAME_ROSTER))
MALFORMED_FORMS = (
    "{name}%zz",
    "%zz{name}",
    "{name}%",
    "%{name}",
    "%z{name}",
    "%2{name}",
    "{name}%z",
    "%a%zz{name}",
    "%25z{name}",
)


class RepeatedKind(StrEnum):
    """Finite table labels for repeated malformed-percent artifact kinds."""

    PERCENT_Z = "%z"
    PERCENT_PERCENT = "%%"
    PERCENT_ZZ = "%zz"
    PERCENT_25Z = "%25z"
    PERCENT_Z_ZZ = "%z%zz"
    MIXED = "mixed"
    DECODED_MIXED = "decoded-mixed"


REPEATED_KINDS = tuple(RepeatedKind)
QUIET_NAMES = ("q", "page", "nan", "hello", "design", "monkey", "author", "nombre")


def repeated_name(name: str, kind: RepeatedKind, k: int) -> str:
    """One repeated malformed artifact spelling around ``name`` at depth ``k``."""
    if kind is RepeatedKind.MIXED:
        return "%z" * k + name + "%2" * k
    if kind is RepeatedKind.DECODED_MIXED:
        return "%25z" * k + name + "%z" * k
    return str(kind) * k + name


def all_malformed_forms(name: str) -> list[str]:
    """Every fixed malformed form plus every repeated kind at k=1..12 around ``name``."""
    forms = [form.format(name=name) for form in MALFORMED_FORMS]
    for kind in REPEATED_KINDS:
        forms.extend(repeated_name(name, kind, k) for k in range(1, 13))
    return forms
