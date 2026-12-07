"""The cap ledger's row type and the four decisions a cap can represent."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["CONFIGURED", "DERIVED", "FIELD_DEFAULT", "SAFETY", "CapRow"]

#: Sized from measured RAM/CPU at start, within a documented floor and ceiling.
DERIVED: Final[str] = "derived"
#: Operator decision: an environment knob with documented bounds at the config edge.
CONFIGURED: Final[str] = "configured"
#: A safety bound: refuses abuse (bombs, floods, unbounded growth) and stays fixed.
SAFETY: Final[str] = "safety"
#: A class attribute default: the instance, caller, policy, or environment supplies the value.
FIELD_DEFAULT: Final[str] = "field-default"


@dataclass(frozen=True)
class CapRow:
    """One inventoried literal cap: where it lives and the decision behind it."""

    module: str
    name: str
    klass: str
    rationale: str
    knob: str = ""
